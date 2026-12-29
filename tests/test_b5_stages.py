"""Offline Fluent mutation boundaries; only SDK calls are simulated."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from omp_platform.jobs.supervision import SolveGuard
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.execution import solve_control
from omp_platform.tx.udf import source_definition
from pyfluent_mcp_compat.backends.regional import setup_case
from pyfluent_mcp_compat.backends.regional_udf import compile_and_load, restart_solver
from pyfluent_mcp_compat.backends.steady import apply_stage, configure_flow, run_stage, surface_fluxes
from omp_platform.tx.transient import run_transient
from pyfluent_mcp_compat.backends.transient_runner import transient_io


def run_transient_stage(backend, session, params, settings, index, guard, methods, stages, *, run_dir, final=False):
    """Exercise both sides of the production port against an isolated solver session."""
    io = transient_io(session, settings, methods, guard)
    return run_transient(io, params, settings, index, guard, methods, stages, run_dir=run_dir,
                         checkpoint=backend.checkpoint if backend is not None else None, final=final)


class RecordingControl:
    """Small adapter-test callback with no platform handles on its interface."""
    __slots__ = ('checks', 'owner_checks', 'published')
    tx_id = 'tx-test'
    segmented = True

    def __init__(self):
        self.checks = 0
        self.owner_checks = 0
        self.published = []

    def __call__(self):
        self.checks += 1

    def check_owner(self):
        self.owner_checks += 1

    def publish(self, sample):
        self.published.append(sample)


class ReportChecks(unittest.TestCase):
    def test_unobserved_physical_time_cannot_start_a_transient_batch(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Mock()
            session.rp_vars.return_value = False
            with self.assertRaisesRegex(ValueError, 'missing_transient_flow_time'):
                run_transient_stage(None, session, dict(time_step_s=.1, num_time_steps=1, max_iter_per_step=5),
                                    {'physics': {}}, 0, RecordingControl(), {}, [], run_dir=Path(tmp))
            session.settings.file.start_transcript.assert_not_called()

    def test_failed_step_size_readback_blocks_iteration(self):
        with tempfile.TemporaryDirectory() as tmp:
            session = Mock()
            session.rp_vars.return_value = 0.
            run = session.settings.solution.run_calculation
            for observed in (None, .01, float('nan')):
                run.transient_controls.time_step_size.get_state.return_value = observed
                with self.subTest(observed=observed), self.assertRaisesRegex(ValueError, 'time_step_size'):
                    run_transient_stage(None, session, dict(time_step_s=.1, num_time_steps=1, max_iter_per_step=5),
                                        {'physics': {}}, 0, RecordingControl(), {}, [], run_dir=Path(tmp))
                run.dual_time_iterate.assert_not_called()

    def test_contradictory_native_samples_cannot_supply_a_flux(self):
        session = Mock()
        reports = session.settings.solution.report_definitions
        reports.surface.get_object_names.return_value = []
        reports.surface.__delitem__ = Mock()
        report = reports.surface.create.return_value
        report.report_type.get_state.return_value = 'surface-massflowrate'
        report.surface_names.get_state.return_value = ['out']
        reports.compute.return_value = [{'omp_surface_0': [2.]}, {'omp_surface_0': [-2.]}]
        settings = dict(physics={'energy': False}, material={}, conditions={'out': {'kind': 'pressure-outlet'}})
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            surface_fluxes(session, settings, guard=RecordingControl())
        reports.surface.__delitem__.assert_called_once_with('omp_surface_0')


class StageChecks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.run = self.project / 'runs' / 'case'
        self.store = RunStore(self.run)
        self.store.init_run(decision='stage')
        grant = self.store.get_active_grant()
        self.guard = SolveGuard(self.store, None, grant, {}, RecordingControl.tx_id)
        from tests.test_planar_sources import inputs, normalized
        raw, cfg, _ = inputs('quad')
        self.spec = normalized(raw)
        self.recipe = cfg['sources']
        self.bind()

    def bind(self):
        self.plan = compile_transaction_plan(self.spec, {'solve_spec': True}, registered_source='grid.msh')
        preview = {'context': {'capabilities': {'product_version': '24.2.0', 'build_id': '10192'}}}
        self.control = solve_control(self.plan, None, self.guard, preview)

    def revoke(self, *args, **kwargs):
        self.store.revoke_active_grant(reason='stop before next mutation')

    def test_existing_udf_without_verified_rollback_remains_untouched(self):
        # Only compiler discovery is external. The real template, hashes and rollback ledger are checked.
        with patch('omp_platform.tx.udf.compiler_probe', return_value=dict(status='ok', dependencies={'cc': 'b' * 64})):
            self.spec['udf'], content = source_definition(self.spec, self.recipe)
            self.bind()
            source = self.project / self.spec['udf']['rel_path']
            source.parent.mkdir(parents=True)
            source.write_bytes(content)
            staged = self.run / '_fluent_cwd' / 'omp_sources.c'
            staged.parent.mkdir()
            staged.write_bytes(content)
            session = Mock()
            with self.assertRaisesRegex(ValueError, 'udf_library_already_exists'):
                compile_and_load(session, self.run, self.plan.spec_ir.extras, self.control)
            self.assertEqual(staged.read_bytes(), content)
            session.tui.define.user_defined.use_built_in_compiler.assert_not_called()

    def test_restart_requires_a_new_healthy_session_on_bound_build(self):
        old, new = Mock(), Mock()
        backend = Mock()
        backend.close_session.return_value = {'exited': True, 'wait_confirmed': True}
        new.get_fluent_version.return_value.value = '24.2.0'
        for replacement, build, healthy in ((old, 10192, True), (new, 10193, True), (new, 10192, False)):
            backend._require_session.side_effect = [old, replacement]
            replacement.application_runtime.get_build_info.return_value.build_id = build
            replacement.health_check.is_serving = healthy
            with self.subTest(build=build, healthy=healthy), self.assertRaisesRegex(ValueError, 'host_mismatch'):
                restart_solver(backend, self.plan, self.control)
        backend._require_session.side_effect = [old, new]
        new.health_check.is_serving = True
        self.assertIs(restart_solver(backend, self.plan, self.control), new)

    def test_regional_revocation_during_zone_check_blocks_first_export(self):
        from omp_platform.tx.simulation_spec import normalize_project
        from tests.test_regional_spec import conduction, executable
        spec, _ = normalize_project(executable(conduction()))
        plan = compile_transaction_plan(spec, {'regional_setup': True}, registered_source='grid.msh')
        session = Mock()
        cells = session.settings.setup.cell_zone_conditions
        cells.fluid.get_object_names.return_value = []
        cells.solid.get_object_names.side_effect = lambda: self.revoke() or ['cell-1']
        with self.assertRaisesRegex(RunStoreError, 'permission_denied'):
            setup_case(session, plan, self.run, self.control, {})
        session.settings.file.write_case.assert_not_called()

    def test_revocation_while_closing_blocks_relaunch(self):
        backend = Mock()
        backend.close_session.side_effect = lambda **kw: (self.revoke() or {'exited': True, 'wait_confirmed': True})
        with self.assertRaisesRegex(RunStoreError, 'permission_denied'):
            restart_solver(backend, self.plan, self.control)
        backend.connect.assert_not_called()

    def test_revocation_after_report_creation_blocks_definition_writes(self):
        session = Mock()
        setup = session.settings.setup
        for zones in (setup.cell_zone_conditions.fluid, setup.cell_zone_conditions.solid):
            zones.get_object_names.return_value = []
        setup.general.solver.time.get_state.return_value = 'steady'
        setup.models.energy.enabled.get_state.return_value = True
        session.settings.solution.controls.equations.get_state.return_value = {'temperature': True}
        planes = session.settings.results.surfaces.plane_surface
        planes.get_object_names.return_value = []
        planes.create.side_effect = self.revoke
        plane = Mock()
        plane.method.allowed_values.return_value = ['yz-plane']
        planes.__getitem__ = Mock(return_value=plane)
        target = dict(kind='surface', reduction='area_average', field='pressure_pa',
                      zones=['cut'], plane={'axis': 'x', 'position_m': .3})
        settings = dict(physics=dict(solver='conduction', energy=True), materials={}, cells={}, faces={},
                        interfaces={}, measurements={'pressure': target})
        with self.assertRaisesRegex(RunStoreError, 'permission_denied'):
            configure_flow(session, settings, write=True, guard=self.control)
        planes.create.assert_called_once_with('cut')
        plane.method.set_state.assert_not_called()

    def test_revocation_during_first_stage_write_blocks_next_changed_equation(self):
        session = Mock()
        eq = session.settings.solution.controls.equations
        eq.get_state.side_effect = [{'flow': False}, {'flow': True}]
        eq.set_state.side_effect = self.revoke
        schemes = session.settings.solution.methods.discretization_scheme
        schemes.get_state.return_value = {'mom': 'first-order-upwind'}
        params = dict(equations={'flow': True}, discretization={'mom': 'second-order-upwind'})
        with self.assertRaisesRegex(RunStoreError, 'permission_denied'):
            apply_stage(session, params, guard=self.control)
        eq.set_state.assert_called_once_with({'flow': True})
        schemes.set_state.assert_not_called()

    def test_lease_loss_after_transcript_start_blocks_iteration_and_native_cleanup(self):
        grant = self.store.get_active_grant()
        self.store.transition_solve_job('job', 'submit', grant_id=grant['grant_id'], preview_sha256='preview')
        job = self.store.transition_solve_job('job', 'claim', worker='owner')
        self.guard = SolveGuard(self.store, 'owner', grant, {}, RecordingControl.tx_id)
        self.bind()
        session = Mock()
        with patch('time.time', return_value=job['lease_until'] - 1) as clock:
            def expire(*, file_name):
                clock.return_value = job['lease_until'] + 1

            session.settings.file.start_transcript.side_effect = expire
            with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
                run_stage(session, {'iterations': 2}, self.run / 'steady.trn', guard=self.control)
        session.settings.file.start_transcript.assert_called_once()
        session.settings.solution.run_calculation.iterate.assert_not_called()
        session.settings.file.stop_transcript.assert_not_called()

    def test_revocation_during_step_size_change_blocks_iteration_and_history(self):
        session = Mock()
        session.rp_vars.return_value = 0.
        run = session.settings.solution.run_calculation
        dt = run.transient_controls.time_step_size
        dt.set_state.side_effect = self.revoke
        dt.get_state.return_value = .1
        with self.assertRaisesRegex(RunStoreError, 'permission_denied'):
            run_transient_stage(None, session, dict(time_step_s=.1, num_time_steps=1, max_iter_per_step=5),
                                {'physics': {}}, 0, self.control, {}, [], run_dir=self.run)
        run.dual_time_iterate.assert_not_called()
        session.settings.file.stop_transcript.assert_called_once()
        self.assertFalse((self.run / 'solve/time_history.jsonl').exists())

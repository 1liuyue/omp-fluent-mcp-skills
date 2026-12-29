"""Offline configuration, readback and measured-iteration convergence regression tests based on PyFluent demos."""
from copy import deepcopy
from contextlib import nullcontext
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from tests._demo_fixtures import prepare_synthetic_project as prepare_case_project
from omp_platform.jobs.convergence import Convergence
from omp_platform.tx import compile_transaction_plan, reconcile_post_solve
from omp_platform.tx.execution import solve_control
from omp_platform.tx.segments import SegmentJournal
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends import monitored
from pyfluent_mcp_compat.backends.steady import verify_residual_basis, verify_residual_criteria
from tests.test_b5_monitoring import monitor_guard
from tests.test_b5_stages import RecordingControl


def case_spec(case_id: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        path = prepare_case_project(Path(tmp), case_id)
        return json.loads((path / 'project.json').read_bytes())


def planar_isothermal() -> dict:
    """2D planar laminar slice derived from 01-mixing-elbow for unit-depth and residual tests."""
    raw = case_spec('01-mixing-elbow')
    raw['source'].update(
        dimension=2,
        planar_depth=dict(value=1., unit='m', origin='unit depth slice', confirmed=True),
    )
    raw['physics'].update(turbulence='laminar', energy=False)
    raw['acceptance'] = dict(mass_balance_rel_tol=0.001)
    raw['boundaries'] = dict(
        inlet=dict(kind='velocity-inlet', zone='cold-inlet', velocity_m_s=0.4),
        outlet=dict(kind='pressure-outlet', zone='outlet',
                    gauge_pressure=dict(value=0., unit='Pa', origin='PyFluent mixing_elbow', confirmed=True)),
        top_wall=dict(kind='wall', zone='top_wall'),
        bottom_wall=dict(kind='wall', zone='bottom_wall'),
    )
    raw['solution'] = dict(initialization='hybrid', stages=[dict(iterations=150)])
    return raw


def planar_thermal() -> dict:
    raw = planar_isothermal()
    raw['physics']['energy'] = True
    raw['acceptance']['energy_balance_rel_tol'] = .01
    for bc in raw['boundaries'].values():
        if bc['kind'] == 'wall':
            bc['heat_flux_w_m2'] = 1.
        else:
            bc['temperature_k'] = 300.
    return raw


class Criteria(unittest.TestCase):
    def test_automatic_pressure_and_compiled_reports(self):
        raw = planar_isothermal()
        raw['boundaries']['inlet']['zone'] = 'feed'
        spec, _ = normalize_project(raw)
        cfg = spec['solution']
        self.assertEqual(cfg['residual_criteria'], dict.fromkeys(['continuity', 'x-velocity', 'y-velocity'], .001))
        plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='mesh')
        setup = plan.ops[1].params
        self.assertEqual(setup['extra_reports'], [('feed', 'pressure_pa'), ('outlet', 'pressure_pa')])
        numeric = next(op.params for op in plan.ops if op.op_type == 'setup_numerics')
        monitor = plan.ops[-2].params['monitor']
        self.assertEqual(numeric['residual_criteria'], monitor['residual_limits'])
        self.assertEqual(monitor['residual_sources']['continuity'], 'fluent-242-global')
        tracker = Convergence.from_spec(spec, 0)
        for i in range(1, 10):
            flux = {'feed': dict(mass_flow_kg_s=1., pressure_pa=10.+i),
                    'outlet': dict(mass_flow_kg_s=-1., pressure_pa=i)}
            result = tracker.sample(dict.fromkeys(cfg['residual_criteria'], .0001), flux, 0., iteration=i*10)
        self.assertEqual(result['decision'], 'converged')
        self.assertEqual(list(result['observables'].values()), [10.])

    def test_default_temperature_and_species(self):
        raw = case_spec('01-mixing-elbow')
        cfg = normalize_project(raw)[0]['solution']
        self.assertEqual(cfg['residual_criteria']['energy'], 1e-6)
        self.assertEqual(cfg['stages'][0]['monitor']['observables']['temperature:outlet']['relative_tol'], 0.)
        mixture = case_spec('04-species-transport')
        for model, key in [('sst-k-omega', 'omega'), ('k-epsilon-realizable', 'epsilon')]:
            mixture['physics']['turbulence'] = model
            cfg = normalize_project(mixture)[0]['solution']
            self.assertEqual(set(cfg['residual_criteria']), set(
                ['continuity', 'x-velocity', 'y-velocity', 'z-velocity', 'k', key, 'h2o', 'o2']))
            self.assertEqual(set(cfg['residual_criteria'].values()), {.001})
            self.assertEqual({v['species'] for v in cfg['stages'][0]['monitor']['observables'].values()},
                             {'h2o', 'o2'})

    def test_explicit_override_and_conflicts(self):
        raw = planar_thermal()
        sol = raw['solution']
        sol['residual_criteria'] = {'energy': 1e-10}
        new, _ = normalize_project(raw)
        monitor = new['solution']['stages'][0]['monitor']
        self.assertEqual(monitor['residual_limits']['energy'], 1e-10)
        self.assertEqual(monitor['residual_sources']['energy'], 'explicit')
        self.assertEqual(monitor['residual_limits']['continuity'], .001)
        self.assertNotIn('monitor', sol['stages'][0])
        limits = dict(monitor['residual_limits'], energy=1e-6)
        sol['stages'][0]['monitor'] = dict(residual_limits=limits)
        with self.assertRaisesRegex(ValueError, 'residual conflict for energy'):
            normalize_project(raw)
        sol['residual_criteria'] = {}
        sol['stages'].append(dict(iterations=200, monitor=dict(residual_limits=monitor['residual_limits'])))
        with self.assertRaisesRegex(ValueError, 'stage 1: residual conflict'):
            normalize_project(raw)
        sol['stages'].pop()
        self.assertEqual(normalize_project(raw)[0]['solution']['residual_criteria'], limits)
        limits.pop('energy')
        with self.assertRaisesRegex(ValueError, 'every coupled residual'):
            normalize_project(raw)

    def test_basis_explicit_limits_and_unsupported_physics(self):
        raw = planar_thermal()
        sol = raw['solution']
        sol['residual_scaling'] = 'local'
        spec, _ = normalize_project(raw)
        limits = spec['solution']['residual_criteria']
        self.assertEqual(set(limits.values()), {1e-5})
        for mode, norm in [('unscaled', False), ('global', True)]:
            sol.update(residual_scaling=mode, normalize_residuals=norm, residual_criteria={})
            with self.assertRaisesRegex(ValueError, 'explicit criteria'):
                normalize_project(raw)
            sol['residual_criteria'] = limits
            self.assertEqual(normalize_project(raw)[0]['solution']['residual_criteria'], limits)
        raw['physics']['time_mode'] = 'transient'
        with self.assertRaises(ValueError):
            normalize_project(raw)

    def test_readback_requires_active_equations_exact_basis_and_limit(self):
        opts = dict(criterion_type='absolute', normalize=False, print=True,
                    residual_values=dict(scale_residuals=True, compute_local_scale=True, reporting_option='global'))
        basis = dict(scaling='global', normalize=False)
        self.assertEqual(verify_residual_basis(opts, basis)['scaling'], 'global')
        for changes in [dict(criterion_type='relative'), dict(normalize=True), dict(print=False),
                        dict(residual_values={}), dict(residual_values=dict(opts['residual_values'], reporting_option='local'))]:
            with self.assertRaises(ValueError):
                verify_residual_basis(dict(opts, **changes), basis)
        row = dict(monitor=True, check_convergence=True, absolute_criteria=1e-10)
        verify_residual_criteria({'energy': row}, {'energy': 1e-10})
        for key, val in [('monitor', False), ('check_convergence', False), ('absolute_criteria', 1.0001e-10)]:
            with self.assertRaises(ValueError):
                verify_residual_criteria({'energy': dict(row, **{key: val})}, {'energy': 1e-10})

    def test_native_only_explicit_opt_out(self):
        raw = planar_isothermal()
        raw['solution']['stages'][0]['monitor'] = None
        self.assertNotIn('monitor', normalize_project(raw)[0]['solution']['stages'][0])
        raw['solution']['stages'].append(dict(iterations=30))
        with self.assertRaisesRegex(ValueError, 'all stages'):
            normalize_project(raw)


class MeasuredWindow(unittest.TestCase):
    def setUp(self):
        self.spec = normalize_project(planar_thermal())[0]
        self.tracker = Convergence.from_spec(self.spec, 0)
        self.residuals = dict.fromkeys(self.tracker.policy['residual_limits'], 1e-8)
        self.fluxes = {'cold-inlet': dict(mass_flow_kg_s=.001, heat_rate_w=1., temperature_k=300.),
                       'outlet': dict(mass_flow_kg_s=-.001, heat_rate_w=-3., temperature_k=302.),
                       'top_wall': dict(heat_rate_w=1.), 'bottom_wall': dict(heat_rate_w=1.)}

    def observe(self, step, **outlet):
        fluxes = deepcopy(self.fluxes)
        fluxes['outlet'].update(outlet)
        return self.tracker.sample(self.residuals, fluxes, 0., iteration=step)

    def test_adiabatic_mixing_joint_limits_and_watt_only(self):
        raw = planar_thermal()
        for role, bc in raw['boundaries'].items():
            if bc['kind'] == 'wall':
                bc['heat_flux_w_m2'] = 0.
                self.fluxes[bc['zone']]['heat_rate_w'] = 0.
        feed = deepcopy(raw['boundaries']['inlet'])
        feed.update(zone='hot-inlet', temperature_k=310.)
        raw['boundaries']['second'] = feed
        self.fluxes.update({'hot-inlet': dict(mass_flow_kg_s=.001, heat_rate_w=3., temperature_k=310.),
                            'outlet': dict(mass_flow_kg_s=-.002, heat_rate_w=-3.75, temperature_k=305.)})
        with self.assertRaisesRegex(ValueError, 'adiabatic'):
            normalize_project(raw)
        limits = raw['acceptance']
        limits.update(energy_reference_w=100., energy_balance_abs_tol_w=.2)
        for absolute, relative, passed in ((.2, .01, False), (.3, .001, False), (.25, .01, True), (.25, None, True)):
            limits.update(energy_balance_abs_tol_w=absolute, energy_balance_rel_tol=relative)
            if relative is None:
                del limits['energy_reference_w']
            spec, _ = normalize_project(raw)
            tracker = Convergence.from_spec(spec, 0)
            row = tracker.sample(self.residuals, self.fluxes, 0., iteration=10)
            self.assertEqual(row['balanced'], passed)
            self.assertEqual(row['metrics']['energy_balance_abs_err_w'], .25)
            self.assertEqual('energy_balance_rel_err' in row['metrics'], relative is not None)
            report = reconcile_post_solve(spec, row['metrics'])
            self.assertEqual(report['overall_verdict'], 'EVIDENCE-COMPLETE' if passed else 'FAIL')
        self.assertEqual(reconcile_post_solve(spec, {'mass_balance_rel_err': 0})['overall_verdict'], 'UNKNOWN')

    def test_reference_depth_and_inlet_modes_are_not_implicit_solver_defaults(self):
        raw = planar_thermal()
        raw['source']['reference_depth'] = dict(value=2, unit='mm', origin='test', confirmed=True)
        with self.assertRaisesRegex(ValueError, 'unit depth'):
            normalize_project(raw)
        raw['source'].pop('reference_depth')
        plan = compile_transaction_plan(normalize_project(raw)[0], {'solve_spec': True}, registered_source='input')
        self.assertEqual(plan.ops[1].params['planar']['integral_scale'], 1.)
        self.assertEqual(plan.ops[1].params['conditions']['cold-inlet']['inlet_method'], 'normal-velocity')
        raw['boundaries']['inlet']['inlet_method'] = 'normal-mass-flow-rate'
        with self.assertRaisesRegex(ValueError, 'inlet_method'):
            normalize_project(raw)

    def test_true_span_and_streak_reset(self):
        for i in range(1, 51):
            self.assertIn('collecting_window', self.observe(i)['reasons'])
        self.assertEqual(self.observe(51)['consecutive'], 1)
        self.assertEqual(self.observe(52)['consecutive'], 2)
        self.assertIn('conservation', self.observe(53, heat_rate_w=-2.)['reasons'])
        self.assertEqual([self.observe(i)['decision'] for i in (54, 55, 56)], ['continue', 'continue', 'converged'])
        with self.assertRaisesRegex(ValueError, 'non_increasing_iteration'):
            self.observe(56)
        self.tracker = Convergence.from_spec(self.spec, 0)
        self.assertIn('collecting_window', self.observe(57)['reasons'])

    def run_batches(self, budget, *, periodic=False, interrupt=False):
        from tests.test_pub_checkpoints import CheckpointWriter

        spec = deepcopy(self.spec)
        stage = spec['solution']['stages'][0]
        stage['iterations'] = budget
        if periodic:
            stage['monitor']['segment_batches'] = 2
        plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='mesh')
        settings = plan.ops[1].params
        params = plan.ops[-2].params
        step = 0
        session = Mock()
        switches = {}
        self.methods = {}
        self.checkpoints = []
        for name in self.residuals:
            eq = Mock()
            eq.monitor.get_state.return_value = True
            node = eq.check_convergence
            node.get_state.return_value = True
            node.set_state.side_effect = lambda value, flag=node: setattr(flag.get_state, 'return_value', value)
            switches[name] = eq
        session.settings.solution.monitor.residual.equations = switches
        self.switches = switches

        class Writer(CheckpointWriter):
            def checkpoint(writer, label):
                self.assertTrue(all(eq.check_convergence.get_state() is True for eq in switches.values()))
                if step:
                    self.checkpoints.append(step)
                writer.iteration = step or None
                return super().checkpoint(label)

        def iterate(session, params, path, collect, *, guard):
            guard()
            self.assertTrue(all(eq.check_convergence.get_state() is False for eq in switches.values()))
            if isinstance(interrupt, BaseException):
                raise interrupt
            if interrupt:
                raise RuntimeError('solver interrupted')
            path.write_text('offline batch')

        def read(path, count):
            nonlocal step
            step += 5
            return dict(initial_iteration=step-5, completed=5, stop='converged', pathology={},
                        last=dict(iter=step, values=self.residuals))

        def verify(session, settings, methods, phase, *, final):
            self.assertTrue(final)
            self.assertEqual(phase, 'stage_0_end')
            self.assertTrue(all(eq.check_convergence.get_state() is True for eq in switches.values()))

        with (tempfile.TemporaryDirectory() as tmp,
              patch.dict(os.environ, OMP_FLUENT_CONFIG=str(Path(tmp) / 'user/config.toml')),
              patch.object(monitored, 'run_stage', side_effect=iterate),
              patch.object(monitored, 'stage_result', side_effect=read),
              patch.object(monitored, 'surface_reports', return_value=nullcontext(lambda: self.fluxes)),
              patch.object(monitored, 'verify_settings', side_effect=verify)):
            guard = monitor_guard(Path(tmp), spec, segmented=periodic)
            writer = Writer(guard.store.run_dir)
            preview = dict(preview_sha256='P', context={}, snapshot_sha256=guard.store.get_kv('spec_snapshot_sha256'))
            journal = SegmentJournal(guard, writer, preview, 'J') if periodic else None
            control = solve_control(plan, writer, guard, preview, journal)
            control.configure(0)
            control.configured(0, self.methods, [])
            result = monitored.monitored_stage(session, settings, 0, control, self.methods, [])
            self.recovery_state = guard.store.get_recovery_state()
            return result

    def test_periodic_checkpoint_and_final_save_use_restored_flags(self):
        stage = self.run_batches(300, periodic=True)
        self.assertEqual(stage['completed'], 65)
        self.assertEqual(self.checkpoints, [10, 20, 30, 40, 50, 60, 65])
        events = self.methods['steady_residual_switches']
        self.assertEqual([v['action'] for v in events], ['suppress', 'restore'] * 7)
        self.assertEqual([v['after_batch'] for v in events[1::2]], [2, 4, 6, 8, 10, 12, 13])
        for entry in events:
            self.assertEqual(entry['check_convergence'],
                             {k: entry['action'] == 'restore' for k in self.residuals})

    def test_solver_exception_restores_all_native_checks(self):
        with self.assertRaisesRegex(RuntimeError, 'solver interrupted'):
            self.run_batches(300, interrupt=True)
        self.assertTrue(all(eq.check_convergence.get_state() is True for eq in self.switches.values()))
        self.assertEqual(self.methods['steady_residual_switches'][-1]['action'], 'restore')

    def test_failed_cleanup_does_not_hide_hard_stop_or_crash(self):
        for first in (ValueError('nan_or_inf'), RuntimeError('license_lost'), SystemError('crash')):
            with self.subTest(reason=str(first)), patch.object(
                    monitored, '_restore_fluent_early_stop', side_effect=RuntimeError('restore failed')):
                with self.assertRaises(type(first)) as caught:
                    self.run_batches(300, periodic=True, interrupt=first)
                self.assertIs(caught.exception, first)
                self.assertEqual(str(caught.exception.__cause__), 'restore failed')
                self.assertFalse(self.checkpoints)
                self.assertEqual([s['action'] for s in self.methods['steady_residual_switches']], ['suppress'])

    def test_worker_ends_at_first_joint_pass_and_publishes_replayable_evidence(self):
        stage = self.run_batches(300)
        self.assertEqual((stage['stop'], stage['completed']), ('converged', 65))
        for row in stage['batches']:
            replay = self.tracker.sample(row['last']['values'], row['fluxes'], row['age_s'],
                                         iteration=row['last']['iter'])
            self.assertEqual(replay['decision'], row['decision'])
            self.assertEqual(replay['reasons'], row['reasons'])
            self.assertEqual(replay['diagnosis'], row['diagnosis'])
        self.assertEqual(row['reasons'], ['all_checks_passed'])

    def test_worker_recalls_without_a_recovery_plan_or_repeated_advice(self):
        self.residuals['continuity'] = .02
        stage = self.run_batches(75)
        self.assertIsNone(self.recovery_state)
        self.assertNotIn('recoveries', self.methods)
        receipts = [r['diagnostic_memory'] for r in stage['batches'] if 'diagnostic_memory' in r]
        self.assertEqual([r['iteration'] for r in receipts if r['onset']], [55])
        self.assertIn('residual-stagnation-diagnosis', receipts[-1]['recommended_ids'][0])
        self.assertEqual(stage['stop'], 'iteration_limit')

    def test_native_convergence_cannot_override_actual_span_or_budget(self):
        stage = self.run_batches(40)
        self.assertEqual((stage['stop'], stage['completed']), ('iteration_limit', 40))
        self.assertEqual(stage['batches'][-1]['reasons'], ['collecting_window', 'iteration_limit'])

    def test_real_short_batches_and_no_fixed_extension(self):
        for step in (100, 110, 120, 130, 140, 141, 142):
            self.assertEqual(self.observe(step)['decision'], 'continue')
        for step in (150, 151):
            self.assertEqual(self.observe(step)['decision'], 'continue')
        result = self.observe(152)
        self.assertEqual(result['decision'], 'converged')
        self.assertEqual(result['span_iterations'], 52)

    def test_drift_despite_small_increment_and_low_residuals(self):
        for i in range(1, 20):
            result = self.observe(i*10, temperature_k=301.+i*.004)
        self.assertIn('unstable_observables', result['reasons'])
        target = result['stability']['target:temperature:outlet']
        self.assertGreater(target['drift'], .01)
        self.assertLess(target['range'], .01)

    def test_pressure_residual_and_mass_failures_are_identified(self):
        self.residuals['continuity'] = .002
        result = self.observe(10, mass_flow_kg_s=-.0007)
        self.assertIn('continuity', result['residual_failures'])
        self.assertIn('mass_balance_rel_err', result['balance_failures'])
        self.assertIn('conservation', result['reasons'])
        self.assertIn('residuals', result['reasons'])

    def test_never_fabricate_missing_or_stale_evidence(self):
        for v in (None, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                self.observe(10, temperature_k=v)
        with self.assertRaises(ValueError):
            self.tracker.sample(self.residuals, self.fluxes, 61., iteration=10)
        with self.assertRaisesRegex(ValueError, 'missing_iteration'):
            self.tracker.sample(self.residuals, self.fluxes, 0.)
        self.residuals.pop('energy')
        with self.assertRaisesRegex(ValueError, 'missing_or_stale'):
            self.observe(10)

    def test_no_new_policy_can_fall_back_to_implicit_stricter_limit(self):
        self.spec['solution']['residual_criteria']['energy'] = 1e-10
        with self.assertRaisesRegex(ValueError, 'inconsistent_frozen'):
            Convergence.from_spec(self.spec, 0)

    def test_numerics_enables_absolute_criterion_from_none_but_rejects_relative(self):
        from types import SimpleNamespace
        from pyfluent_mcp_compat.backends.steady import numerics

        class _Val:
            def __init__(self, v):
                self._v = v
            def get_state(self):
                return self._v
            def set_state(self, v):
                self._v = v
            def is_active(self):
                return True

        class _Eq:
            def __init__(self):
                self.monitor = _Val(False)
                self.check_convergence = _Val(False)
                self.absolute_criteria = _Val(1e-3)

        class _EqGroup(dict):
            def get_state(self):
                return {k: {'monitor': v.monitor.get_state(), 'check_convergence': v.check_convergence.get_state(),
                            'absolute_criteria': v.absolute_criteria.get_state()} for k, v in self.items()}

        class _Opts:
            def __init__(self, criterion_type):
                self.criterion_type = _Val(criterion_type)
            def get_state(self):
                return {'residual_values': {'scale_residuals': True, 'compute_local_scale': False},
                        'normalize': False, 'criterion_type': self.criterion_type.get_state(), 'print': True}

        def _make_session(criterion_type):
            eqs = _EqGroup(continuity=_Eq())
            opts = _Opts(criterion_type)
            return SimpleNamespace(settings=SimpleNamespace(solution=SimpleNamespace(
                monitor=SimpleNamespace(residual=SimpleNamespace(options=opts, equations=eqs)),
                methods=SimpleNamespace(p_v_coupling=SimpleNamespace(flow_scheme=_Val('SIMPLE'), is_active=lambda: True),
                                        discretization_scheme=_Val({'mom': 'second-order-upwind'})),
                controls=SimpleNamespace(
                    equations=_Val({'flow': True}),
                    p_v_controls=_Val({'a': 1}),
                    relaxation_factor=SimpleNamespace(is_active=lambda: False),
                    under_relaxation=SimpleNamespace(is_active=lambda: False),
                    pseudo_time_explicit_relaxation_factor=SimpleNamespace(is_active=lambda: False),
                ),
            )))

        params = {'residual_scaling': 'global', 'normalize_residuals': False, 'residual_criteria': {'continuity': 1e-4}}
        out = numerics(_make_session('none'), params, guard=RecordingControl())
        self.assertEqual(out['residual_basis']['criterion'], 'absolute')
        self.assertTrue(out['residual_criteria']['continuity']['monitor'])
        self.assertTrue(out['residual_criteria']['continuity']['check_convergence'])
        self.assertEqual(out['residual_criteria']['continuity']['absolute_criteria'], 1e-4)
        with self.assertRaisesRegex(ValueError, 'residual criterion'):
            numerics(_make_session('relative'), params, guard=RecordingControl())

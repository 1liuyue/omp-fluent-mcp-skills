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
from omp_platform.ir import compile_case_graph
from pyfluent_mcp_compat.backends import monitored

from tests.test_b5_monitoring import monitor_guard
from pyfluent_mcp_compat.backends.monitored import verify_residual_basis, verify_residual_criteria
from tests.test_b5_stages import RecordingControl


def case_spec(case_id: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        path = prepare_case_project(Path(tmp), case_id)
        return json.loads((path / 'project.json').read_bytes())


from tests._demo_fixtures import planar_isothermal


def planar_thermal():
    raw = planar_isothermal()
    raw['physics']['thermal']['enabled'] = True
    raw['acceptance']['relative_tolerances']['energy'] = .01
    raw['execution']['stages'][0]['monitor'] = dict(batch_iterations=5, window=2, consecutive=3,
        min_span_iterations=50, max_sample_age_s=1, absolute_tol_kg_s=1e-8, relative_tol=.001)
    for role, bc in raw['boundaries'].items():
        if bc['kind'] == 'wall':
            bc['values'] = dict(heat_flux_w_m2=1.)
        else:
            bc['values']['temperature_k'] = 300.
    return raw


class Criteria(unittest.TestCase):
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


    def test_defaults_and_opt_out(self):
        for raw in (planar_isothermal(), planar_thermal(), case_spec('04-species-transport')):
            raw['execution']['stages'][0]['monitor'] = {}
            stage = compile_case_graph(raw)['spec']['execution']['stages'][0]
            limits = stage['monitor']['residual_limits']
            self.assertIn('continuity', limits)
            self.assertEqual('energy' in limits, raw['physics']['thermal']['enabled'])
            for name in raw['physics'].get('species', {}).get('components', [])[:-1]:
                self.assertIn(name, limits)
            self.assertTrue(stage['monitor']['observables'])
            raw['execution']['stages'][0]['monitor'] = None
            self.assertNotIn('monitor', compile_case_graph(raw)['spec']['execution']['stages'][0])

    def test_override_and_invalid_limits(self):
        raw = planar_isothermal()
        stage = raw['execution']['stages'][0]
        stage['residual_targets'] = {'continuity': 1e-7}
        frozen = compile_case_graph(raw)['spec']['execution']['stages'][0]
        self.assertEqual(frozen['monitor']['residual_limits']['continuity'], 1e-7)
        for invalid in ({'continuity': 0}, {'energy': 1e-6}, {'continuity': float('nan')}):
            stage['residual_targets'] = invalid
            with self.assertRaises(ValueError):
                compile_case_graph(raw)


class MeasuredWindow(unittest.TestCase):
    def setUp(self):
        self.spec = compile_case_graph(planar_thermal())['spec']
        self.tracker = Convergence.from_spec(self.spec, 0)
        self.residuals = dict.fromkeys(self.tracker.policy['residual_limits'], 1e-8)
        self.fluxes = {'cold-inlet': dict(mass_flow_kg_s=.001, heat_rate_w=1., temperature_k=300.),
                       'outlet': dict(mass_flow_kg_s=-.001, heat_rate_w=-3., temperature_k=302.),
                       'top_wall': dict(heat_rate_w=1.), 'bottom_wall': dict(heat_rate_w=1.)}

    def observe(self, step, **outlet):
        fluxes = deepcopy(self.fluxes)
        fluxes['outlet'].update(outlet)
        return self.tracker.sample(self.residuals, fluxes, 0., iteration=step)

    def test_joint_energy_limits(self):
        raw = planar_thermal()
        raw['acceptance']['energy_reference_w'] = 100.
        self.fluxes['outlet']['heat_rate_w'] = -2.75
        for absolute, relative, passed in ((.2, .01, False), (.3, .001, False), (.25, .01, True), (.25, None, True)):
            limits = raw['acceptance']
            limits['conservation_tolerances'] = dict(energy=absolute)
            limits['relative_tolerances'] = dict(mass=.001, **({'energy': relative} if relative else {}))
            spec = compile_case_graph(raw)['spec']
            tracker = Convergence.from_spec(spec, 0)
            row = tracker.sample(self.residuals, self.fluxes, 0., iteration=10)
            self.assertEqual(row['balanced'], passed)
            self.assertEqual(row['metrics']['energy_balance_abs_err_w'], .25)
            self.assertEqual('energy_balance_rel_err' in row['metrics'], relative is not None)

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
        stage = spec['execution']['stages'][0]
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

        from contextlib import contextmanager

        @contextmanager
        def transcript(session, path, *, guard):
            session.settings.solution.run_calculation.iterate.side_effect = (
                lambda iter_count: iterate(session, params, path, None, guard=guard))
            yield

        driver = Mock(spec=[])
        driver.spec = spec
        driver.boundary_rates = lambda control: {
            clause: {'fluxes': {role: self.fluxes[bc['zone']][key]
                                for role, bc in spec['expanded_boundaries'].items() if key in self.fluxes[bc['zone']]}}
            for clause, key in (('mass', 'mass_flow_kg_s'), ('energy', 'heat_rate_w'))}
        driver.report = lambda family, kind, zones, control, field: self.fluxes[zones[0]]['temperature_k']
        with (tempfile.TemporaryDirectory() as tmp,
              patch.dict(os.environ, OMP_FLUENT_CONFIG=str(Path(tmp) / 'user/config.toml')),
              patch('pyfluent_mcp_compat.fluent242.adapter.iteration_transcript', transcript),
              patch('omp_platform.post.trn_parser.stage_result', side_effect=read)):
            guard = monitor_guard(Path(tmp), spec, segmented=periodic)
            writer = Writer(guard.store.run_dir)
            preview = dict(preview_sha256='P', context={}, snapshot_sha256=guard.store.get_kv('spec_snapshot_sha256'))
            journal = SegmentJournal(guard, writer, preview, 'J') if periodic else None
            control = solve_control(plan, writer, guard, preview, journal)
            control.configure(0)
            control.configured(0, self.methods, [])
            result = monitored.monitored_stage(session, settings, 0, control, self.methods, [], driver=driver,
                                               verify=lambda: verify(session, settings, self.methods, "stage_0_end", final=True))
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
        self.spec['execution']['stages'][0]['monitor']['policy_version'] = 100
        with self.assertRaisesRegex(ValueError, 'inconsistent_frozen'):
            Convergence.from_spec(self.spec, 0)

"""Joint convergence and replay checks against public inputs."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.convergence.criteria import convergence_plan, validate_step_residuals
from omp_platform.jobs.convergence import Convergence
from omp_platform.post.solve_evidence import replay_steady_batch, verify_steady_reload
from omp_platform.post.trn_parser import stage_result
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from scripts.verify_release_gates import verify_existing_run


def raw(number):
    path = next((Path(__file__).parents[1] / 'demo').glob(f'*/{number:02d}-*/spec.json'))
    return json.loads(path.read_bytes())


class Acceptance(unittest.TestCase):
    def test_replay_raw_logs_not_receipt_values(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'batch.trn'
            path.write_text('iter continuity x-velocity y-velocity time/iter\n'
                            '83 0.0004 0.0001 0.0001 0:00:00 0\n')
            row = dict(stage_result(path, 1), stage=0, batch=1, remaining=0)
            cfg = dict(iterations=1, monitor=dict(batch_iterations=1))
            def replay():
                return replay_steady_batch(path, row, cfg, stage_index=0, batch_number=1, completed=0)
            self.assertEqual(replay()['iter'], 83)
            row['last']['values']['continuity'] = 0
            with self.assertRaisesRegex(ValueError, 'transcript_mismatch'):
                replay()
            row['completed'] = True
            with self.assertRaisesRegex(ValueError, 'invalid_batch_progress'):
                replay()

    def test_exact_partial_batch_budget_and_missing_monitor(self):
        for n, reason in ((5, 'insufficient_monitor_budget'), (7, 'insufficient_monitor_budget'), (8, 'missing_monitor')):
            with self.subTest(n=n):
                spec, _ = normalize_project(raw(n))
                plan = convergence_plan(spec)[0]
                self.assertEqual(plan['reason'], reason)
                self.assertFalse(plan['acceptance_possible'])
                if 'minimum_iterations' in plan:
                    stage = spec['solution']['stages'][0]
                    for offset in (-1, 0):
                        stage['iterations'] = plan['minimum_iterations'] + offset
                        self.assertEqual(convergence_plan(spec)[0]['acceptance_possible'], offset == 0)

    def test_transient_each_step_requires_complete_finite_equations(self):
        for value in (None, True, float('nan'), float('inf'), -1., .002):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_step_residuals(dict(last_residuals={'x': value}), {'x': .001})
        with self.assertRaisesRegex(ValueError, 'missing_transient'):
            validate_step_residuals(dict(last_residuals={}), {'x': .001})
        validate_step_residuals(dict(last_residuals={'x': .001}), {'x': .001})

    def test_force_measurement_is_a_joint_target(self):
        spec, _ = normalize_project(raw(7))
        tracker = Convergence.from_spec(spec, 0)
        targets = {o['measurement']: 1. for o in tracker.observables.values() if 'measurement' in o}
        self.assertTrue(targets)
        fluxes = {tracker.roles[r]: {'mass_flow_kg_s': rate, 'pressure_pa': 1.} for r, rate in
                  [('inlet', 1.), ('outlet', -1.)]}
        residuals = {k: 0. for k in tracker.policy['residual_limits']}
        with self.assertRaisesRegex(ValueError, 'invalid_monitored_measurement'):
            tracker.sample(residuals, fluxes, 0., iteration=1)
        for i in range(1, 11):
            sample = tracker.sample(residuals, fluxes, 0., iteration=i*25,
                                    measurements={k: i % 2 for k in targets})
        self.assertIn('unstable_observables', sample['reasons'])
        for i in range(11, 21):
            sample = tracker.sample(residuals, fluxes, 0., iteration=i*25, measurements=targets)
        self.assertEqual(sample['decision'], 'converged')

    def test_regional_monitor_includes_explicit_measurements(self):
        item = raw(2)
        item['measurements'] = {'out_temp': dict(kind='surface', role='outlet', field='temperature_k',
                                              reduction='area_average', absolute_tol=.01)}
        spec, _ = normalize_project(item)
        tracker = Convergence.from_spec(spec, 0)
        self.assertIn('measurement:out_temp', convergence_plan(spec)[0]['targets'])
        audit = dict(matrix=[], metrics={}, observables={})
        with patch('omp_platform.post.regional_balance.thermal_balance', return_value=audit):
            with self.assertRaisesRegex(ValueError, 'invalid_monitored_measurement'):
                tracker.sample({}, {}, 0., iteration=1)

    def test_preview_sampling_and_reload_use_the_same_frozen_measurements(self):
        for explicit in (False, True):
            item = raw(7)
            reports = item['measurements']
            drag, lift = [name for name, m in reports.items() if m['quantity'].endswith('_coefficient')]
            reports[lift]['absolute_tol'] = .01
            if explicit:
                item['solution']['stages'][0]['monitor']['measurements'] = [lift]
            spec, _ = normalize_project(item)
            before = json.dumps(spec, sort_keys=True)
            plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='sample.msh.h5')
            settings = next(op.params for op in plan.ops if op.op_type == 'configure_flow')
            policy = next(op.params['monitor'] for op in plan.ops if op.op_type == 'solve_stage')
            live = Convergence.for_settings(policy, settings)
            replay = Convergence.from_spec(spec, 0)
            self.assertEqual(live.policy, replay.policy)
            self.assertEqual(sorted(live.observables), convergence_plan(spec)[0]['targets'])
            self.assertIn('measurement:' + lift, live.observables)
            self.assertEqual('measurement:' + drag in live.observables, not explicit)
            self.assertEqual(json.dumps(spec, sort_keys=True), before)
            fluxes = {live.roles[r]: dict(mass_flow_kg_s=rate, pressure_pa=1.)
                      for r, rate in [('inlet', 1.), ('outlet', -1.)]}
            limits = dict.fromkeys(policy['residual_limits'], 0.)
            measured = {lift: 1., drag: 1.}
            last = live.sample(limits, fluxes, 0., iteration=1, measurements=measured)
            stage = dict(last=dict(values=limits, iter=1), batches=[last], stop='converged')
            self.assertEqual(verify_steady_reload(replay, stage, fluxes, measured), last['metrics'])
            measured[lift] += .02
            with self.assertRaisesRegex(ValueError, 'reload_observable_mismatch'):
                verify_steady_reload(Convergence.from_spec(spec, 0), stage, fluxes, measured)

    def test_selected_replay_missing_store_cannot_fall_back(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / 'missing'
            self.assertEqual(verify_existing_run(missing)['reason'], 'run_not_found')
            self.assertFalse(missing.exists())

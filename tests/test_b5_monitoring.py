"""Controlled steady monitoring with an offline SDK and a real transaction ledger."""
from contextlib import nullcontext
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from omp_platform.jobs.supervision import SolveGuard
from omp_platform.spec_identity import canonical_digest, normalized_identity, physical_intent
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.execution import solve_control
from omp_platform.tx.monitoring import MonitorIO, _adjust, run_monitor
from omp_platform.tx.simulation_spec import normalize_project
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from pyfluent_mcp_compat.backends.monitored import monitored_stage


def recovery_spec():
    raw = {
        'schema_version': 2,
        'source': {'kind': 'mesh', 'rel_path': 'inputs/geometry/grid.msh.h5', 'sha256': 'a' * 64,
                   'dimension': 3, 'coord_unit': 'm', 'cell_count': 100},
        'physics': {'time_mode': 'steady', 'solver': 'pressure-based', 'turbulence': 'sst-k-omega',
                    'energy': False, 'operating_pressure_pa': 101325.0},
        'materials': {'water': {'name': 'water', 'density_kg_m3': 998.0, 'viscosity_pa_s': 0.001}},
        'regions': {'fluid': 'water'},
        'boundaries': {
            'feed': {'kind': 'velocity-inlet', 'zone': 'feed', 'velocity_m_s': 1.0,
                     'turbulence_intensity': 0.05, 'viscosity_ratio': 10.0},
            'out': {'kind': 'pressure-outlet', 'zone': 'out',
                    'gauge_pressure': {'value': 0.0, 'unit': 'Pa', 'origin': 'test', 'confirmed': True},
                    'turbulence_intensity': 0.05, 'viscosity_ratio': 10.0},
            'wall': {'kind': 'wall', 'zone': 'wall'},
        },
        'characteristic_length': {'value': 0.02, 'unit': 'm', 'origin': 'test', 'confirmed': True},
        'solution': {
            'initialization': 'hybrid',
            'coupling': 'SIMPLE',
            'pseudo_time_method': 'off',
            'residual_criteria': {'continuity': 0.001, 'x-velocity': 0.001, 'y-velocity': 0.001,
                                  'z-velocity': 0.001, 'k': 0.001, 'omega': 0.001},
            'stages': [{'iterations': 100, 'monitor': {
                'batch_iterations': 10, 'window': 2, 'recovery': [{'urf_pressure': 0.25}]
            }}],
        },
        'acceptance': {'mass_balance_rel_tol': 1e-3},
        'resources': {'max_cores': 2, 'max_ram_gb': 8.0, 'max_wall_seconds': 300, 'min_free_disk_gb': 1.0},
        'confirmed': True,
        'origin': 'unit-test',
    }
    return normalize_project(raw)[0]


def monitor_guard(root, spec, *, segmented=False):
    store = RunStore(root)
    snapshot = root / 'input/spec-snapshot.json'
    snapshot.parent.mkdir(parents=True)
    digest = canonical_digest(spec)
    snapshot.write_text(json.dumps(dict(spec=spec, spec_sha256=digest,
                                        **normalized_identity(spec, physical_intent(spec)))), encoding='utf-8')
    store.init_run(decision='monitor', spec_sha256=digest, snapshot_file_sha256=sha256_file(snapshot))
    actions = ['solve', 'deliver'] if segmented else ['solve']
    if spec['solution']['stages'][0]['monitor'].get('recovery'):
        actions.append('recover')
    grant = store.get_active_grant()
    if segmented:
        store.transition_solve_job('J', 'submit', grant_id=grant['grant_id'], preview_sha256='P')
        store.transition_solve_job('J', 'claim', worker='W')
        return SolveGuard(store, 'W', grant, {}, '')
    tx, _ = store.begin_transaction(idempotency_key='J', layer='solve', preview_sha256='P',
                                    request={'patch': {'solve_spec': True}}, grant_id=grant['grant_id'],
                                    required_actions=actions)
    return SolveGuard(store, None, grant, {}, tx['tx_id'])


class Monitoring(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_CONFIG=str(self.root / 'user/config.toml')))
        self.spec = recovery_spec()

    def test_control_cannot_commit_a_missing_stage_or_publish_arbitrary_progress(self):
        guard = monitor_guard(self.root, self.spec)
        plan = compile_transaction_plan(self.spec, {'solve_spec': True}, registered_source='mesh')
        control = solve_control(plan, FakeFluentBackend(), guard, {'context': {}})
        with self.assertRaisesRegex(ValueError, 'unexpected_terminal_save'):
            control.final_directory()
        with self.assertRaises(AttributeError):
            control.publish({'decision': 'converged', 'remaining': 0})
        control.configure(0)
        with self.assertRaisesRegex(ValueError, 'unexpected_stage'):
            control.configure(0)
        with self.assertRaisesRegex(ValueError, 'unexpected_terminal_save'):
            control.final_directory()
        self.assertFalse(guard.store.list_artifacts())
        with guard.store._connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM events WHERE action = 'sample'").fetchall())

    def test_unknown_or_non_numeric_baseline_never_spends_a_recovery_attempt(self):
        policy = self.spec['solution']['stages'][0]['monitor']
        for i, value in enumerate((None, True, float('nan'), -0.1, 1.5)):
            with self.subTest(value=value):
                guard = monitor_guard(self.root / f'baseline-{i}', self.spec)
                backend = FakeFluentBackend(initial_state={'urf_pressure': value})
                backend.connect()
                with self.assertRaisesRegex(ValueError, 'relaxation baseline'):
                    _adjust(backend, guard, .05, policy, stage_index=0)
                self.assertIsNone(guard.store.get_recovery_state())
                self.assertNotEqual(backend.read_state()['urf_pressure'], .25)

    def test_revocation_during_checkpoint_cannot_charge_a_recovery_attempt(self):
        guard = monitor_guard(self.root, self.spec)

        class StoppedBackend(FakeFluentBackend):
            def checkpoint(adapter, label):
                ref = super().checkpoint(label)
                guard.store.revoke_active_grant()
                return ref

        backend = StoppedBackend(initial_state={'urf_pressure': .3})
        backend.connect()
        policy = self.spec['solution']['stages'][0]['monitor']
        with self.assertRaisesRegex(RunStoreError, 'revoked'):
            _adjust(backend, guard, .05, policy, stage_index=0)
        self.assertIsNone(guard.store.get_recovery_state())
        self.assertEqual(backend.read_state(), {'urf_pressure': .3})

    def test_revocation_inside_apply_prevents_relaxation_write(self):
        guard = monitor_guard(self.root, self.spec)
        store = guard.store

        class RevokedBackend(FakeFluentBackend):
            def apply_plan(adapter, plan, check):
                self.assertFalse(hasattr(check, 'store'))
                self.assertFalse(hasattr(check, 'grant'))
                store.revoke_active_grant()
                super().apply_plan(plan, check)

        backend = RevokedBackend(initial_state={'urf_pressure': .3, 'urf_momentum': .7})
        backend.connect()
        policy = self.spec['solution']['stages'][0]['monitor']
        with self.assertRaisesRegex(RunStoreError, 'revoked'):
            _adjust(backend, guard, .05, policy, stage_index=0)
        self.assertEqual(backend.read_state(), {'urf_pressure': .3, 'urf_momentum': .7})

    def test_trial_rechecks_frozen_limits_and_compensates_worsening_without_reiterating(self):
        guard = monitor_guard(self.root, self.spec)
        plan = compile_transaction_plan(self.spec, {'solve_spec': True}, registered_source='mesh')

        class TrialBackend(FakeFluentBackend):
            def rollback(adapter, checkpoint_ref, *, check):
                self.assertFalse(hasattr(check, 'store'))
                self.assertIsNot(getattr(check, '__self__', None), guard)
                self.assertTrue(all(switches.values()), 'cleanup must not mutate the reloaded checkpoint')
                return super().rollback(checkpoint_ref, check=check)

        backend = TrialBackend(initial_state={'urf_pressure': .3, 'urf_momentum': .7})
        backend.connect()
        settings = plan.ops[1].to_dict()['params']
        settings['residual_criteria'] = dict.fromkeys(settings['residual_criteria'], 1.)
        methods, verification, steps = {}, [], []
        switches = {}
        reads = 0

        def suppress(names):
            switches.update(dict.fromkeys(names, False))
            return list(names)

        def restore(names):
            switches.update(dict.fromkeys(names, True))

        def iterate(count, path):
            self.assertTrue(switches and not any(switches.values()))
            steps.append(count)
            path.write_text('offline transcript')

        def result(path, count):
            nonlocal reads
            reads += 1
            if reads == 1:
                raise LookupError('Missing residual history')
            end = sum(steps)
            value = .02 if end <= 60 else .03
            return dict(initial_iteration=end-count, completed=count, pathology={},
                        last=dict(iter=end, values=dict.fromkeys(switches, value)))

        def verify(phase, final):
            self.assertTrue(all(switches.values()))
            verification.append((phase, final, backend.read_state()['urf_pressure']))

        fluxes = dict(feed=dict(mass_flow_kg_s=1., pressure_pa=10.), out=dict(mass_flow_kg_s=-1., pressure_pa=1.))
        io = MonitorIO(suppress=suppress, restore=restore, iterate=iterate, result=result, verify=verify,
                       reports=lambda extra, measurements: nullcontext(lambda: (fluxes, {})))
        with self.assertRaisesRegex(ValueError, 'residual_worsening'):
            run_monitor(plan, backend, guard, None, 0, settings, methods, [], io)
        self.assertEqual(steps, [10]*8)
        self.assertEqual(reads, 9)
        self.assertEqual(verification, [('stage_0_recovery', False, .25)])
        self.assertTrue(all(switches.values()))
        self.assertEqual(backend.read_state(), {'urf_pressure': .3, 'urf_momentum': .7})
        self.assertEqual(guard.store.get_recovery_state()['halt_reason'], 'residual_worsening')
        recovery, = methods['recoveries']
        self.assertEqual((recovery['batch'], recovery['change']), (6, {'urf_pressure': .25}))

    def test_lost_worker_cannot_mutate_next_equation_or_restore_old_switches(self):
        guard = monitor_guard(self.root, self.spec, segmented=True)
        tx, _ = guard.store.begin_transaction(idempotency_key='J:part:0', layer='solve', preview_sha256='P',
                                              worker='W', request={'segment': 0})
        guard.tx_id = tx['tx_id']
        plan = compile_transaction_plan(self.spec, {'solve_spec': True}, registered_source='mesh')
        backend = FakeFluentBackend()
        backend.connect()
        control = solve_control(plan, backend, guard, {'context': {}})
        control.configure(0)
        control.configured(0, {}, [])
        eqs = {}
        session = Mock()
        session.settings.solution.monitor.residual.equations = eqs
        writes = []
        deadline = guard.store.get_kv('solve_job')['lease_until']
        with patch('time.time', return_value=deadline - 5) as clock:
            def expire(name, value):
                writes.append((name, value))
                clock.return_value = deadline + 1

            stage = plan.ops[-2].params
            for name in stage['monitor']['residual_limits']:
                eq = eqs[name] = Mock()
                eq.monitor.get_state.return_value = eq.check_convergence.get_state.return_value = True
                eq.check_convergence.set_state.side_effect = lambda v, key=name: expire(key, v)
            with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
                monitored_stage(session, plan.ops[1].params, 0, control, {}, [])
        self.assertEqual(writes, [(next(iter(eqs)), False)])

"""Recovery evidence at the measured monitor, segment ledger and solver RPC seam."""
from contextlib import nullcontext
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.jobs.supervision import SolveGuard
from omp_platform.post.trn_parser import stage_result
from omp_platform.project import init_project_run
from omp_platform.recovery import RecoveryStateMachine
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx import compile_transaction_plan
from omp_platform.tx.execution import solve_control
from omp_platform.tx.monitoring import MonitorIO, _adjust
from omp_platform.tx.segments import SegmentJournal
from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._demo_fixtures import prepare_synthetic_project
from tests.test_b5_monitoring import monitor_guard, recovery_spec
from tests.test_convergence_policy import planar_isothermal
from tests.test_pub_checkpoints import CheckpointWriter
from tests.workstation import isolated_workstation


def _freeze(root, *, iterations=150, recoveries=1):
    project = prepare_synthetic_project(root, '01-mixing-elbow')
    raw = planar_isothermal()
    raw['figures'] = []
    raw['solution'].update(coupling='SIMPLE', stages=[dict(iterations=iterations, monitor=dict(
        batch_iterations=10, window=2, recovery=[{'urf_pressure': .25}]))])
    (project / 'project.json').write_text(json.dumps(raw), encoding='utf-8')
    run = init_project_run(project, decision='offline monitor', run_id='trial', task_budget={'recoveries': recoveries})
    store = RunStore(run['run_dir'])
    grant = store.get_active_grant()
    store.transition_solve_job('J', 'submit', grant_id=grant['grant_id'], preview_sha256='P')
    return store


class _Solver(CheckpointWriter):
    """Synthetic solver only; file pairing, transcript parsing and all policy are real."""
    def __init__(self, root):
        super().__init__(root)
        self.controls = FakeFluentBackend(initial_state={'urf_pressure': .3, 'urf_momentum': .7,
                                                        'solution_available': True})
        self.controls.connect()
        self.readback = self.controls.readback
        self.apply_plan = self.controls.apply_plan
        self.iteration = 0
        self.methods = {}
        self.suppressed = set()

    def suppress(self, names):
        self.suppressed.update(names)
        return list(names)

    def verify(self, phase, final):
        if self.suppressed:
            raise AssertionError('early stop still suppressed during ' + phase)

    def iterate(self, count, path):
        value = .02 if self.iteration < 60 else .0001
        rows = ['  iter continuity x-velocity y-velocity time/iter']
        for remaining in reversed(range(count)):
            self.iteration += 1
            rows.append(f' {self.iteration} {value} {value} {value} 0:00:01 {remaining}')
        path.write_text('\n'.join(rows) + '\n', encoding='utf-8')

    def monitor(self, store):
        store.transition_solve_job('J', 'claim', worker='W')
        guard = SolveGuard(store, 'W', store.get_active_grant(), {}, '')
        preview = dict(preview_sha256='P', context={}, snapshot_sha256=store.get_kv('spec_snapshot_sha256'))
        journal = SegmentJournal(guard, self, preview, 'J')
        spec = store.verify_spec_snapshot_integrity()['spec']
        plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='mesh')
        control = solve_control(plan, self, guard, preview, journal)
        journal.begin('setup')
        control.configure(0)
        control.configured(0, self.methods, [])
        fluxes = {'cold-inlet': dict(mass_flow_kg_s=1., pressure_pa=10.),
                  'outlet': dict(mass_flow_kg_s=-1., pressure_pa=1.)}
        io = MonitorIO(suppress=self.suppress, restore=self.suppressed.difference_update,
                       iterate=self.iterate, result=stage_result, verify=self.verify,
                       reports=lambda extra, measurements: nullcontext(lambda: (fluxes, {})))
        return control.monitor(0, plan.ops[1].params, self.methods, [], io)


def _exit_during_trial(root, run_dir, sender, release):
    class Interrupted(_Solver):
        def iterate(self, count, path):
            if self.iteration == 70:
                sender.send(self.controls.read_state()['urf_pressure'])
                sender.close()
                if not release.wait(15):
                    raise TimeoutError('parent did not inspect the pending trial')
                os._exit(73)
            super().iterate(count, path)

    with isolated_workstation(root):
        Interrupted(run_dir).monitor(RunStore(run_dir))


class Recovery(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(isolated_workstation(self.root))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_CONFIG=str(self.root / 'config.toml'),
                                     OMP_FLUENT_ALLOWED_ROOTS=str(self.root)))

    def test_five_hard_stops_are_advisory_in_diagnosis_and_persist_after_saga_rollback(self):
        class Fault(FakeFluentBackend):
            def initialize(self, method, *, check):
                super().initialize(method, check=check)
                if self.reason in ('mesh_topology_corrupt', 'physics_assumption_change'):
                    raise RuntimeError(self.reason)
                self.transcript.write_text(
                    ' iter continuity x-velocity y-velocity time/iter\n'
                    ' 1 -1e-6 1e-6 1e-6 0:00:01 1\n'
                    ' 2 1e-6 1e-6 1e-6 0:00:01 0\n' if self.reason == 'nan_or_inf'
                    else self.reason.replace('_', ' ') + '\n', encoding='utf-8')
                return stage_result(self.transcript, 2)

        for reason in ('negative_cell_volume', 'nan_or_inf', 'license_lost', 'mesh_topology_corrupt',
                       'physics_assumption_change'):
            with self.subTest(reason=reason):
                store = RunStore(self.root / reason)
                store.init_run(decision='offline hard stop')
                backend = Fault()
                backend.reason = reason
                backend.transcript = store.run_dir / 'solve/fault.trn'
                server = OmpMcpServer(backend=backend, allowed_roots=[self.root])
                args = {'run_dir': str(store.run_dir)}
                server.call_tool('connect', args)
                server.call_tool('set_workflow_phase', dict(args, layer='solve'))
                diagnosis = server.call_tool('recovery_diagnose', dict(args, symptom=reason))
                self.assertEqual(diagnosis['action'], 'halt_hard_boundary')
                self.assertFalse(diagnosis['persisted'])
                self.assertIsNone(store.get_recovery_state())
                preview = server.call_tool('solve_control', dict(args, action='initialize'))
                result = server.call_tool('cfd_transaction', dict(args, patch=preview['patch'],
                                          preview_sha256=preview['preview_sha256'], idempotency_key='init'))
                self.assertEqual(result['status'], 'rolled_back', result)
                self.assertNotIn('initialized', backend.read_state())
                reopened = RunStore(store.run_dir)
                tx, = reopened.list_transactions()
                self.assertEqual(tx['outcome'], 'rollback_verified')
                machine = RecoveryStateMachine.from_dict(reopened.get_recovery_state())
                self.assertTrue(machine.halted)
                self.assertEqual((machine.halt_reason, machine.attempts), ('hard_boundary:' + reason, 0))
                decision = machine.evaluate(symptom='stagnation', current_residual=.1,
                                            proposed_changes={'urf_pressure': .2})
                self.assertEqual((decision.action, decision.verdict), ('halt', 'BLOCKED'))

    def test_invalid_scalar_or_equation_cannot_consume_an_attempt_or_move_the_checkpoint(self):
        for value, reason in ((-.1, 'negative_residual'), (float('nan'), 'nan_or_inf'), (float('inf'), 'nan_or_inf')):
            for vector in (False, True):
                with self.subTest(value=value, vector=vector):
                    machine = RecoveryStateMachine()
                    machine.evaluate(symptom='stagnation', current_residual=1., checkpoint_ref='before',
                                     proposed_changes={'urf_pressure': .25})
                    decision = machine.evaluate(symptom='stagnation', current_residual=.9 if vector else value,
                                                equation_residuals={'x-velocity': value} if vector else None,
                                                checkpoint_ref='after', proposed_changes={'urf_pressure': .2})
                    self.assertEqual((decision.action, decision.reason), ('halt_hard_boundary', 'hard_boundary:' + reason))
                    self.assertEqual((machine.attempts, machine.best_checkpoint_ref), (1, 'before'))
                    if vector:
                        self.assertEqual(decision.details['equation'], 'x-velocity')

    def test_adjustment_starts_a_new_measured_window_in_committed_history(self):
        store = _freeze(self.root)
        solver = _Solver(store.run_dir)
        result = solver.monitor(store)
        self.assertEqual((result['stop'], result['completed']), ('converged', 140))
        reopened = RunStore(store.run_dir)
        setup, trigger, adjustment, trial = reopened.list_transactions()
        self.assertEqual([t['outcome'] for t in (setup, trigger, adjustment, trial)], ['committed'] * 4)
        before, changed, after = [json.loads(t['readback_json']) for t in (trigger, adjustment, trial)]
        self.assertFalse(before['restartable'])
        self.assertFalse(changed['restartable'])
        self.assertTrue(after['restartable'])
        step, = after['methods']['recoveries']
        self.assertEqual(step['change'], {'urf_pressure': .25})
        self.assertEqual((step['tx_id'], step['checkpoint']), (adjustment['tx_id'], before['resume_ref']))
        self.assertEqual(adjustment['checkpoint_ref'], before['resume_ref'])
        self.assertEqual(trial['checkpoint_ref'], changed['resume_ref'])
        rows = after['batches']
        self.assertEqual([row['batch'] for row in rows if row['window_reset']], [7])
        self.assertEqual((rows[0]['samples'], rows[0]['span_iterations']), (1, 0))
        self.assertEqual((rows[1]['trial_ratio_before'], rows[1]['trial_ratio_after']), (20., .1))
        self.assertEqual(reopened.task_usage()['used']['recoveries'], 1)

    def test_e3_10_worker_exits_after_one_improved_sample(self):
        store = _freeze(self.root)
        ctx = multiprocessing.get_context('spawn')
        receiver, sender = ctx.Pipe(duplex=False)
        release = ctx.Event()
        worker = ctx.Process(target=_exit_during_trial, args=(self.root, store.run_dir, sender, release))
        worker.start()
        sender.close()
        try:
            self.assertTrue(receiver.poll(25), 'Worker never reached the second trial batch')
            self.assertEqual(receiver.recv(), .25)
            job = store.get_kv('solve_job')
            self.assertEqual((job['state'], job['pid'], job['latest']['batch']), ('running', worker.pid, 7))
            self.assertEqual(job['latest']['residual_ratio'], .1)
            self.assertNotIn('trial_ratio_after', job['latest'])
            before, adjustment, trial = store.list_transactions()[-3:]
            self.assertEqual(job['last_committed_tx'], adjustment['tx_id'])
            self.assertFalse(json.loads(adjustment['readback_json'])['restartable'])
            self.assertEqual(trial['outcome'], 'pending')
            self.assertEqual(job['latest']['tx_id'], trial['tx_id'])
            self.assertEqual(store.get_recovery_state()['best_checkpoint_ref'],
                             json.loads(before['readback_json'])['resume_ref'])
            self.assertEqual(store.task_usage()['remaining']['recoveries'], 0)
            with self.assertRaisesRegex(RunStoreError, 'Live owner'):
                store.transition_solve_job('J', 'reconcile')
        finally:
            receiver.close()
            release.set()
            worker.join(10)
            if worker.is_alive():
                worker.kill()
                worker.join(5)
            code = worker.exitcode
            worker.close()
        self.assertEqual(code, 73)
        reopened = RunStore(store.run_dir)
        job = reopened.transition_solve_job('J', 'reconcile')
        self.assertEqual((job['state'], job['tx_id']), ('unknown-interrupted', trial['tx_id']))
        unresolved, = reopened.has_unresolved_transactions()
        self.assertEqual((unresolved['status'], unresolved['tx_id']), ('unknown-interrupted', trial['tx_id']))
        self.assertFalse(reopened.has_committed_solution())
        self.assertEqual(reopened.get_recovery_state()['attempts'], 1)
        self.assertEqual(reopened.task_usage()['used']['recoveries'], 1)
        for action in ('resume', 'claim', 'retry'):
            with self.subTest(action=action), self.assertRaises(RunStoreError):
                reopened.transition_solve_job('J', action, worker='W2', preview_sha256='P')
        self.assertEqual(reopened.get_kv('solve_job'), job)
        self.assertIsNone(reopened.list_transactions()[-1]['readback_json'])

    def test_verified_rollback_restores_controls_but_not_either_attempt_budget(self):
        store = _freeze(self.root, recoveries=2)
        store.transition_solve_job('J', 'claim', worker='W')
        tx, _ = store.begin_transaction(idempotency_key='J:part:0', layer='solve', preview_sha256='P',
                                         worker='W', request={'segment': 0})
        guard = SolveGuard(store, 'W', store.get_active_grant(), {}, tx['tx_id'])
        monitor = store.verify_spec_snapshot_integrity()['spec']['solution']['stages'][0]['monitor']
        backend = FakeFluentBackend(initial_state={'urf_pressure': .3, 'urf_momentum': .7})
        backend.connect()
        with self.assertRaisesRegex(ValueError, 'recovery_policy_mismatch'):
            _adjust(backend, guard, 20., dict(monitor, recovery=[{'urf_momentum': .25}]), stage_index=0)
        self.assertEqual(store.task_usage()['used']['recoveries'], 0)
        ref = _adjust(backend, guard, 20., monitor, stage_index=0)
        self.assertEqual(backend.read_state(), {'urf_pressure': .25, 'urf_momentum': .7})
        proof = backend.rollback(ref, check=guard.check_owner)
        store.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back', checkpoint_ref=ref,
                                   error={'stage': 'segment', 'rollback': proof})
        self.assertEqual(backend.read_state(), {'urf_pressure': .3, 'urf_momentum': .7})
        reopened = RunStore(store.run_dir)
        self.assertEqual(reopened.list_transactions()[0]['outcome'], 'rollback_verified')
        self.assertEqual(reopened.get_recovery_state()['attempts'], 1)
        self.assertEqual(reopened.task_usage()['remaining']['recoveries'], 1)
        reopened.record_recovery_attempt(tx['tx_id'], 1)
        self.assertEqual(reopened.task_usage()['remaining']['recoveries'], 1)

    def test_adjustment_needs_both_an_entire_trial_and_task_allowance(self):
        for steps, budget, error, reason in ((79, 1, ValueError, 'insufficient_recovery_trial_budget'),
                                             (80, 0, RunStoreError, 'task_recovery_budget_exhausted')):
            with self.subTest(steps=steps, budget=budget):
                store = _freeze(self.root / str(steps), iterations=steps, recoveries=budget)
                solver = _Solver(store.run_dir)
                with self.assertRaisesRegex(error, reason):
                    solver.monitor(store)
                self.assertEqual(solver.iteration, 60)
                self.assertEqual(solver.controls.readback(['urf_pressure']), {'urf_pressure': .3})
                reopened = RunStore(store.run_dir)
                self.assertEqual(reopened.task_usage()['remaining']['recoveries'], budget)
                self.assertFalse(reopened.has_committed_solution())
                if steps == 79:
                    self.assertIsNone(reopened.get_recovery_state())
                    self.assertFalse(reopened.has_unresolved_transactions())

    def test_invalid_checkpoint_receipt_cannot_authorize_an_adjustment(self):
        class Invalid(FakeFluentBackend):
            def checkpoint(self, label):
                return self.receipt

        spec = recovery_spec()
        for index, receipt in enumerate((None, '   ', True)):
            with self.subTest(receipt=receipt):
                guard = monitor_guard(self.root / str(index), spec)
                backend = Invalid(initial_state={'urf_pressure': .3})
                backend.connect()
                backend.receipt = receipt
                with self.assertRaisesRegex(ValueError, 'missing_valid_checkpoint'):
                    _adjust(backend, guard, .02, spec['solution']['stages'][0]['monitor'], stage_index=0)
                self.assertEqual(backend.read_state(), {'urf_pressure': .3})
                state = guard.store.get_recovery_state()
                self.assertEqual((state['attempts'], state['halt_reason']), (0, 'missing_valid_checkpoint'))

    def test_checkpoint_changed_after_trigger_commit_prevents_adjustment(self):
        store = _freeze(self.root)
        solver = _Solver(store.run_dir)

        def readback(fields):
            if fields == ['urf_pressure']:
                label = store.get_kv('solve_job')['checkpoint'].removeprefix('pyfluent-ckpt-')
                (solver.folder / (label + '.dat.h5')).write_bytes(b'changed after commit')
            return solver.controls.readback(fields)

        solver.readback = readback
        with self.assertRaisesRegex(ValueError, 'checkpoint_pair_changed'):
            solver.monitor(store)
        self.assertEqual(solver.iteration, 60)
        self.assertEqual(solver.controls.readback(['urf_pressure']), {'urf_pressure': .3})
        self.assertIsNone(store.get_recovery_state())
        self.assertEqual(store.task_usage()['used']['recoveries'], 0)

    def test_reverted_control_drift_after_trial_cannot_bridge_a_convergence_window(self):
        store = _freeze(self.root)

        class Drift(_Solver):
            def iterate(self, count, path):
                super().iterate(count, path)
                if self.iteration in (90, 100):
                    self.controls.state['urf_pressure'] = .3 if self.iteration == 90 else .25

        solver = Drift(store.run_dir)
        with self.assertRaisesRegex(ValueError, 'recovery_control_drift'):
            solver.monitor(store)
        self.assertEqual(solver.iteration, 90)
        self.assertFalse(store.has_committed_solution())
        self.assertEqual(store.list_transactions()[-1]['outcome'], 'pending')
        self.assertNotEqual(store.get_kv('solve_job')['latest']['decision'], 'converged')

    def test_control_drift_within_trial_cannot_be_counted_as_improvement(self):
        store = _freeze(self.root)

        class Drift(_Solver):
            def iterate(self, count, path):
                super().iterate(count, path)
                if self.iteration in (70, 80):
                    self.controls.state['urf_pressure'] = .3 if self.iteration == 70 else .25

        solver = Drift(store.run_dir)
        with self.assertRaisesRegex(ValueError, 'recovery_control_drift'):
            solver.monitor(store)
        self.assertEqual(solver.iteration, 70)
        reopened = RunStore(store.run_dir)
        self.assertEqual(reopened.get_recovery_state()['attempts'], 1)
        self.assertEqual(reopened.task_usage()['remaining']['recoveries'], 0)
        trial = reopened.list_transactions()[-1]
        self.assertEqual(trial['outcome'], 'pending')
        self.assertIsNone(trial['readback_json'])
        self.assertNotIn('trial_ratio_after', reopened.get_kv('solve_job')['latest'])
        with self.assertRaisesRegex(RunStoreError, 'recovery_halted'):
            reopened.transition_solve_job('J', 'claim', worker='W2')

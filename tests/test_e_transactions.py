"""Crash barriers inside a real Saga: only solver file / RPC operations are offline."""
from contextlib import ExitStack
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import psutil

from omp_platform.jobs.supervision import reserved_workstation_resources, workstation_slot
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.store._external import external_scope
from omp_platform.store._publication import PublicationUncertain
from omp_platform.tx import SagaExecutor, compile_transaction_plan
from pyfluent_mcp_compat.backends.lifecycle import SessionLifetime
from tests._assessment_run import freeze, queue
from tests.test_pub_checkpoints import CheckpointWriter
from tests.workstation import isolated_workstation


class _Solver(CheckpointWriter):
    backend_status = 'simulated'
    backend_name = 'offline-checkpoint'

    def __init__(self, run, barrier):
        super().__init__(run)
        self.barrier = barrier
        self.trace = run / 'solve/rpc.jsonl'

    def record(self, action):
        with self.trace.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(action) + '\n')

    def solve_plan(self, plan, control):
        if control.resume:
            control()
            self.record('restore')
            control.restored()
            raise AssertionError('unexpected continuation after restore')
        control.configure(0)
        self.record('configure')
        self.barrier('after_apply')
        control.configured(0, {}, [])
        raise AssertionError('unexpected continuation after crash point')

    def readback(self, fields):
        result = super().readback(fields)
        self.record(result)
        return result

    def rollback(self, ref, *, check):
        check()
        self.record('rollback')
        return dict(verified=True, checkpoint_ref=ref)


def _plan(store):
    spec = store.verify_spec_snapshot_integrity()['spec']
    return compile_transaction_plan(spec, {'solve_spec': True}, registered_source=spec['source']['rel_path'])


def _execute_until_exit(root, run, window, pipe):
    tempfile.tempdir = str(root)
    with isolated_workstation(root):
        _run_saga(run, window, pipe)


def _run_saga(run, window, pipe):
    store = RunStore(run)

    def barrier(stage):
        if stage == window:
            pipe.send(stage)
            if not pipe.poll(20) or pipe.recv() != 'exit':
                raise TimeoutError('missing exit command')
            pipe.close()
            os._exit(23)

    plan = _plan(store)
    solver = _Solver(run, barrier)
    saga = SagaExecutor(store, solver)
    preview = saga.dry_run(layer='solve', plan=plan)['preview_sha256']
    queue(store, preview)
    store.transition_solve_job('J', 'claim', worker='old')
    commit = store.commit_execution

    def at_commit(tx_id, **evidence):
        barrier('before_commit')
        with patch.object(store, '_project_committed', lambda: barrier('before_projection')):
            return commit(tx_id, **evidence)

    with patch.object(store, 'commit_execution', at_commit), ExitStack() as stack:
        if window == 'before_commit':
            # No SDK process identity is available, so worker death cannot certify SDK exit.
            slot = stack.enter_context(workstation_slot(max_slots=1, reserve_cores=1))
            store.execution_meter = store.reserve_execution('solve', 1, 120).start()
            with external_scope(slot, store.execution_meter):
                SessionLifetime().launch(lambda: solver)
        result = saga.execute(idempotency_key='J', layer='solve', plan=plan, worker='old', preview_sha256=preview)
    raise AssertionError(result)


class TransactionWindows(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(tempfile, 'tempdir', str(self.root)))
        self.enterContext(isolated_workstation(self.root))
        self.store = freeze(self.root)

    def crash(self, window):
        ctx = multiprocessing.get_context('spawn')
        parent, child = ctx.Pipe()
        run = self.store.run_dir
        proc = ctx.Process(target=_execute_until_exit, args=(self.root, run, window, child))
        with parent, child:
            proc.start()
            child.close()
            try:
                self.assertTrue(parent.poll(20), 'worker did not reach barrier')
                self.assertEqual(parent.recv(), window)
                tx, = self.store.list_transactions()
                self.assertEqual(tx['outcome'], 'committed' if window == 'before_projection' else 'pending')
                with self.assertRaisesRegex(RunStoreError, 'Live owner'):
                    self.store.transition_solve_job('J', 'reconcile')
                # Explicit OOB resolution cannot make a still executing write disappear.
                if tx['outcome'] == 'pending':
                    with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
                        self.store.commit_execution(tx['tx_id'], readback={'solution_available': True})
                    with self.assertRaisesRegex(RunStoreError, 'Live owner'):
                        self.store.recover_transaction(tx_id=tx['tx_id'], resolution='mark-aborted', operator='test')
                parent.send('exit')
                proc.join(20)
                self.assertEqual(proc.exitcode, 23)
            finally:
                if proc.is_alive():
                    proc.kill()
                    proc.join(10)
                proc.close()
        return RunStore(run)

    def trace(self):
        path = self.store.run_dir / 'solve/rpc.jsonl'
        return [json.loads(line) for line in path.read_bytes().splitlines()]

    def test_02_exit_after_external_change_before_readback(self):
        self.check_pending_exit('after_apply')
        self.assertEqual(self.trace(), ['configure'])

    def test_03_12_verified_readback_before_sql_then_operator_abort_cannot_clear_execution(self):
        self.check_pending_exit('before_commit')
        self.assertEqual(self.trace(), ['configure', {'solution_available': True}])
        hold, = self.store.external_holds()
        tx, = self.store.list_transactions()
        result = self.store.recover_transaction(tx_id=tx['tx_id'], resolution='mark-aborted', operator='test')
        self.assertEqual(result['outcome'], 'operator_aborted')
        reopened = RunStore(self.store.run_dir)
        self.assertFalse(reopened.has_unresolved_transactions())
        self.assertEqual(reopened.external_holds(), [hold])
        self.assertEqual(reopened.task_usage()['uncertain_attempts'], [hold['attempt_id']])
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            reopened.transition_solve_job('J', 'retry', preview_sha256=tx['preview_sha256'])
        self.assertEqual(reopened.get_kv('solve_job')['state'], 'unknown-interrupted')
        self.assertEqual(reopened.list_transactions()[0]['outcome'], 'operator_aborted')

    def check_pending_exit(self, window):
        store = self.crash(window)
        tx, = store.list_transactions()
        self.assertEqual((tx['outcome'], tx['readback_json']), ('pending', None))
        job = store.transition_solve_job('J', 'reconcile')
        self.assertEqual((job['state'], job['tx_id']), ('unknown-interrupted', tx['tx_id']))
        reopened = RunStore(store.run_dir)
        frozen, = reopened.has_unresolved_transactions()
        self.assertEqual((frozen['status'], frozen['tx_id']), ('unknown-interrupted', tx['tx_id']))
        for action in ('retry', 'resume', 'claim'):
            with self.subTest(action=action), self.assertRaises(RunStoreError):
                reopened.transition_solve_job('J', action, preview_sha256=job['preview_sha256'], worker='new')
        self.assertEqual(reopened.get_kv('solve_job'), job)
        self.assertNotIn('last_committed_tx', job)
        self.assertFalse(reopened.list_artifacts())
        files = list((store.run_dir / 'solve/checkpoints').glob(tx['tx_id'] + '-end.*'))
        self.assertEqual(len(files), 3 if window == 'before_commit' else 0)

    def test_04_lost_commit_ack_and_unavailable_confirmation_never_trigger_compensation(self):
        store = self.store
        plan = _plan(store)
        solver = _Solver(store.run_dir, lambda stage: self.assertEqual(stage, 'after_apply'))
        saga = SagaExecutor(store, solver)
        preview = saga.dry_run(layer='solve', plan=plan)['preview_sha256']
        queue(store, preview)
        store.transition_solve_job('J', 'claim', worker='old')
        connect, project = store._connect, store._project_committed
        lost = False

        def lose_ack():
            nonlocal lost
            if store.transaction_for_key('J:part:0')['status'] == 'committed':
                lost = True
                raise OSError('lost commit acknowledgement')
            return project()

        def fail_confirmation(**kwargs):
            if lost:
                raise OSError('ledger unreachable')
            return connect(**kwargs)

        with patch.object(store, '_connect', fail_confirmation), patch.object(store, '_project_committed', lose_ack):
            with self.assertRaisesRegex(PublicationUncertain, 'commit_confirmation_unavailable'):
                saga.execute(idempotency_key='J', layer='solve', plan=plan, worker='old', preview_sha256=preview)
        restored = RunStore(store.run_dir)
        tx, = restored.list_transactions()
        self.assertEqual(tx['outcome'], 'committed')
        self.assertEqual(restored.get_kv('solve_job')['last_committed_tx'], tx['tx_id'])
        self.assertEqual(self.trace(), ['configure', {'solution_available': True}])
        with self.assertRaisesRegex(RunStoreError, 'Only pending'):
            restored.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back')
        self.assertEqual(restored.list_transactions(), [tx])

    def test_13_live_segment_rollback_must_identify_the_restored_checkpoint(self):
        class NoReference(_Solver):
            def rollback(self, ref, *, check):
                super().rollback(ref, check=check)
                return {'verified': True}

        def fail(stage):
            raise RuntimeError('lost response at ' + stage)

        plan = _plan(self.store)
        saga = SagaExecutor(self.store, NoReference(self.store.run_dir, fail))
        preview = saga.dry_run(layer='solve', plan=plan)['preview_sha256']
        queue(self.store, preview)
        self.store.transition_solve_job('J', 'claim', worker='old')
        result = saga.execute(idempotency_key='J', layer='solve', plan=plan, worker='old', preview_sha256=preview)
        self.assertEqual(self.trace(), ['configure', 'rollback'])
        self.assertEqual(result['status'], 'unknown-interrupted')
        reopened = RunStore(self.store.run_dir)
        self.assertEqual(reopened.has_unresolved_transactions()[0]['tx_id'], result['tx_id'])
        self.assertNotEqual(reopened.list_transactions()[0]['outcome'], 'rollback_verified')

    def test_direct_missing_rollback_reference_and_checkpoint_loss(self):
        from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend
        from pyfluent_mcp_compat.server import OmpMcpServer

        for fault in ('no_reference', 'license_lost', 'invalid_checkpoint'):
            with self.subTest(fault=fault):
                class Fault(FakeFluentBackend):
                    def checkpoint(self, label):
                        if fault == 'license_lost':
                            raise RuntimeError('license_lost')
                        if fault == 'invalid_checkpoint':
                            return True
                        return super().checkpoint(label)

                    def rollback(self, checkpoint_ref, *, check):
                        super().rollback(checkpoint_ref, check=check)
                        return {'verified': True}

                store = RunStore(self.root / fault)
                store.init_run(decision='offline compensation')
                backend = Fault(fail_readback=fault == 'no_reference')
                server = OmpMcpServer(backend=backend, allowed_roots=[self.root])
                run = {'run_dir': str(store.run_dir)}
                server.call_tool('set_workflow_phase', dict(run, layer='solve'))
                self.assertTrue(server.call_tool('connect', run)['connected'])
                change = dict(run, patch={'iterations': 2})
                preview = server.call_tool('cfd_transaction', dict(change, dry_run=True))
                result = server.call_tool('cfd_transaction', dict(
                    change, preview_sha256=preview['preview_sha256'], idempotency_key='direct'))
                reopened = RunStore(store.run_dir)
                tx, = reopened.list_transactions()
                self.assertEqual(backend.read_state()['iterations'], 0)
                if fault == 'no_reference':
                    self.assertEqual(result['status'], 'unknown-interrupted')
                    self.assertEqual(reopened.has_unresolved_transactions()[0]['tx_id'], tx['tx_id'])
                else:
                    self.assertEqual(tx['outcome'], 'rollback_unverified')
                    if fault == 'license_lost':
                        self.assertEqual(reopened.get_recovery_state()['halt_reason'], 'hard_boundary:license_lost')

    def pending(self, *, terminal=False):
        queue(self.store)
        job = self.store.transition_solve_job('J', 'claim', worker='old')
        tx, _ = self.store.begin_transaction(idempotency_key='J' if terminal else 'J:part:0',
                                             layer='solve', preview_sha256='P', worker='old',
                                             request={'patch': {'solve_spec': True}} if terminal else {'segment': 0})
        return job, tx

    def test_changed_snapshot_blocks_worker_before_pending(self):
        queue(self.store)
        self.store.transition_solve_job('J', 'claim', worker='old')
        with (self.store.run_dir / 'input/spec-snapshot.json').open('ab') as stream:
            stream.write(b' ')
        with self.assertRaisesRegex(RunStoreError, 'invalid_spec_snapshot'):
            self.store.begin_transaction(idempotency_key='J:part:0', layer='solve', preview_sha256='P',
                                         worker='old', request={'segment': 0})
        self.assertFalse(self.store.list_transactions())

    def test_completion_cannot_adopt_an_unrelated_transaction_id(self):
        _, tx = self.pending(terminal=True)
        self.store.commit_execution(tx['tx_id'], readback={})
        with self.assertRaisesRegex(RunStoreError, 'matching committed'):
            self.store.transition_solve_job('J', 'completed', worker='old', detail='different-tx')
        self.assertEqual(self.store.get_kv('solve_job')['state'], 'running')
        job = self.store.transition_solve_job('J', 'completed', worker='old', detail=tx['tx_id'])
        self.assertEqual((job['state'], job['detail']), ('completed', tx['tx_id']))

    def test_retry_cannot_use_a_different_workers_compensation(self):
        job, tx = self.pending()
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back',
                                        checkpoint_ref='empty-owned:' + tx['tx_id'])
        blocked = self.store.transition_solve_job('J', 'blocked', worker='old')
        with self.store._connect(write=True) as db:
            db.execute("UPDATE run_kv SET value_json=json_set(value_json,'$.generation',2) WHERE key=?",
                       ('task_tx:' + tx['tx_id'],))
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(job['pid'])):
            with self.assertRaisesRegex(RunStoreError, 'transaction_owner_changed'):
                self.store.transition_solve_job('J', 'retry', preview_sha256='P')
        self.assertEqual(self.store.get_kv('solve_job'), blocked)

    def test_reconcile_cannot_use_a_different_workers_terminal(self):
        job, tx = self.pending(terminal=True)
        self.store.commit_execution(tx['tx_id'], readback={})
        with self.store._connect(write=True) as db:
            db.execute("UPDATE run_kv SET value_json=json_set(value_json,'$.generation',2) WHERE key=?",
                       ('task_tx:' + tx['tx_id'],))
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(job['pid'])):
            with self.assertRaisesRegex(RunStoreError, 'transaction_owner_changed'):
                self.store.transition_solve_job('J', 'reconcile')
        self.assertEqual(self.store.get_kv('solve_job'), job)
        self.assertEqual(self.store.list_transactions()[0]['outcome'], 'committed')

    def test_worker_cannot_publish_after_frozen_snapshot_changes(self):
        _, tx = self.pending()
        snapshot = self.store.run_dir / 'input/spec-snapshot.json'
        with snapshot.open('ab') as stream:
            stream.write(b' ')
        with self.assertRaisesRegex(RunStoreError, 'invalid_spec_snapshot'):
            self.store.commit_execution(tx['tx_id'], readback=dict(segment=0, resume_ref='C0', elapsed_s=1))
        self.assertEqual(self.store.has_unresolved_transactions()[0]['tx_id'], tx['tx_id'])
        self.assertNotIn('checkpoint', self.store.get_kv('solve_job'))

    def test_worker_cannot_publish_when_grant_no_longer_covers_solve(self):
        _, tx = self.pending()
        with self.store._connect(write=True) as db:
            db.execute(
                "INSERT INTO grants (grant_id, scope, allow_actions_json, status, challenge_nonce, proposed_by, created_utc) "
                "VALUES ('lock-deliver', 'write-approved', '[\"deliver\"]', 'active', 'nonce-del', 'test', '2026-01-01T00:00:00Z')"
            )
        with self.assertRaisesRegex(RunStoreError, 'execution_interval_changed'):
            self.store.commit_execution(tx['tx_id'], readback=dict(segment=0, resume_ref='C0', elapsed_s=1))
        self.assertEqual(self.store.has_unresolved_transactions()[0]['tx_id'], tx['tx_id'])
        self.assertNotIn('checkpoint', self.store.get_kv('solve_job'))

    def test_09_reused_pid_cannot_resolve_pending(self):
        job, tx = self.pending()
        with patch('psutil.Process.create_time', return_value=job['process_start'] + 1):
            with self.assertRaisesRegex(RunStoreError, 'process_identity_unverified'):
                self.store.recover_transaction(tx_id=tx['tx_id'], resolution='mark-aborted', operator='test')
        self.assertEqual(self.store.has_unresolved_transactions()[0]['status'], 'pending')

    def test_09_reused_pid_cannot_release_checkpoint(self):
        job, tx = self.pending()
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=dict(
            segment=0, resume_ref='C0', elapsed_s=5, restartable=True))
        with patch('psutil.Process.create_time', return_value=job['process_start'] + 1):
            with self.assertRaisesRegex(RunStoreError, 'process_identity_unverified'):
                self.store.transition_solve_job('J', 'reconcile')
        self.assertEqual(self.store.get_kv('solve_job')['state'], 'running')

    def test_09_13_legacy_compensation_needs_positive_exit_evidence_for_retry(self):
        job, tx = self.pending()
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back',
                                        checkpoint_ref='empty-owned:' + tx['tx_id'])
        self.store.transition_solve_job('J', 'blocked', worker='old')
        reopened = RunStore(self.store.run_dir)
        self.assertEqual(reopened.list_transactions()[0]['outcome'], 'rollback_verified')
        with patch('psutil.Process.create_time', return_value=job['process_start'] + 1):
            with self.assertRaisesRegex(RunStoreError, 'process_identity_unverified'):
                reopened.transition_solve_job('J', 'retry', preview_sha256='P')
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(job['pid'])):
            queued = reopened.transition_solve_job('J', 'retry', preview_sha256='P')
        self.assertNotEqual(queued['job_id'], job['job_id'])
        self.assertEqual(queued['instruction_id'], job['instruction_id'])
        self.assertEqual(queued['grant_id'], job['grant_id'])

    def test_04_11_exit_after_sql_before_projection_then_replace_checkpoint_during_handoff(self):
        store = self.crash('before_projection')
        tx, = store.list_transactions()
        self.assertEqual(tx['outcome'], 'committed')
        self.assertTrue(store.get_run_meta(flush_projections=False)['projection_dirty'])
        projection = store.run_dir / 'run.json'
        self.assertEqual(json.loads(projection.read_bytes())['unresolved_transactions'], [tx['tx_id']])
        self.assertFalse(store.has_unresolved_transactions())
        job = store.transition_solve_job('J', 'reconcile')
        self.assertEqual((job['state'], job['last_committed_tx']), ('resumable', tx['tx_id']))
        self.assertEqual(json.loads(projection.read_bytes())['unresolved_transactions'], [])
        store.transition_solve_job('J', 'resume')
        fresh = store.transition_solve_job('J', 'claim', worker='new')
        self.assertEqual((fresh['generation'], fresh['resume_tx']), (2, tx['tx_id']))
        with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
            store.heartbeat('old')

        # The replacement is self-consistent, but not the checkpoint verified in SQL.
        class SwapDuringProbe(_Solver):
            def source_checkpoint(self, tx_id, *, check):
                before = super().source_checkpoint(tx_id, check=check)
                sidecar = self.folder / (tx['tx_id'] + '-end.ckpt.json')
                meta = json.loads(sidecar.read_bytes())
                data = self.folder / meta['dat_name']
                with data.open('ab') as stream:
                    stream.write(b'changed after verification')
                meta['dat_sha256'] = sha256_file(data)
                sidecar.write_text(json.dumps(meta), encoding='utf-8')
                return before

        solver = SwapDuringProbe(store.run_dir, self.fail)
        result = SagaExecutor(store, solver).execute(idempotency_key='J', layer='solve', plan=_plan(store),
                                                    worker='new', preview_sha256=fresh['preview_sha256'])
        self.assertNotIn('restore', self.trace())
        self.assertIn('checkpoint_changed', result['error'])
        self.assertEqual(self.trace().count('configure'), 1)
        original, failed = RunStore(store.run_dir).list_transactions()
        self.assertEqual(original, tx)
        self.assertNotEqual(failed['outcome'], 'committed')
        self.assertEqual(store.get_kv('solve_job')['checkpoint'], job['checkpoint'])

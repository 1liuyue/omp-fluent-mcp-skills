"""Claim and transaction fences, independent of the host clock and the real solver."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import psutil

from omp_platform.jobs.supervision import SolveGuard
from omp_platform.store import RunStore, RunStoreError
from tests._assessment_run import freeze, queue


class ExecutionOwner(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = freeze(Path(tmp.name))
        queue(self.store)
        self.claim = self.store.transition_solve_job('J', 'claim', worker='W')
        self.expired = patch('time.time', return_value=self.claim['lease_until'] + 1)

    def pending(self, index=None):
        return self.store.begin_transaction(idempotency_key='J' if index is None else f'J:part:{index}',
            layer='solve', preview_sha256='P', worker='W', request={} if index is None else {'segment': index})[0]

    def test_reliable_commit_is_not_an_expired_workers_completion_right(self):
        tx = self.pending()
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback={})
        with self.expired:
            for action in ('completed', 'blocked'):
                with self.subTest(action=action), self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
                    self.store.transition_solve_job('J', action, worker='W', detail=tx['tx_id'])
            with self.assertRaisesRegex(RunStoreError, 'Live owner'):
                self.store.transition_solve_job('J', 'reconcile')
        self.assertEqual(self.store.get_kv('solve_job')['state'], 'running')
        self.assertEqual(self.store.list_transactions()[0]['outcome'], 'committed')

    def test_expired_rpc_cannot_publish_a_checkpoint_but_can_freeze_uncertainty(self):
        tx = self.pending(0)
        with self.expired:
            with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
                self.store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=dict(
                    segment=0, elapsed_s=10, resume_ref='not-verified', restartable=True))
            self.assertEqual(self.store.has_unresolved_transactions()[0]['status'], 'pending')
            self.assertNotIn('checkpoint', self.store.get_kv('solve_job'))
            self.store.finalize_transaction(tx_id=tx['tx_id'], status='unknown-interrupted',
                                            error={'stage': 'lease_lost_after_external_call'})
            with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
                self.store.heartbeat('W', observation={'decision': 'continue'})
        self.assertEqual(self.store.list_transactions()[0]['status'], 'unknown-interrupted')
        self.assertEqual(self.store.transition_solve_job('J', 'interrupt')['state'], 'interrupting')
        self.assertTrue(self.store.has_unresolved_transactions())

    def test_loss_during_external_apply_never_issues_an_unowned_rollback_rpc(self):
        from unittest.mock import Mock
        from omp_platform.tx import compile_transaction_plan, SagaExecutor

        with tempfile.TemporaryDirectory() as tmp:
            store = freeze(Path(tmp))
            spec = store.verify_spec_snapshot_integrity()['spec']
            plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='mesh')
            backend = Mock(backend_name='unit', backend_status='simulated')
            backend.source_checkpoint.return_value = 'empty-owned:before'
            backend.rollback.return_value = {'verified': True, 'checkpoint_ref': 'empty-owned:before'}
            executor = SagaExecutor(store, backend)
            preview = executor.dry_run(layer='solve', plan=plan)['preview_sha256']
            queue(store, preview)
            job = store.transition_solve_job('J', 'claim', worker='rpc-owner')
            with patch('time.time', return_value=job['lease_until'] - 10) as clock:
                def lose_lease(plan, guard):
                    clock.return_value = job['lease_until']
                    guard()
                backend.solve_plan.side_effect = lose_lease
                result = executor.execute(idempotency_key='J', layer='solve', plan=plan,
                                          preview_sha256=preview, worker='rpc-owner')
            backend.solve_plan.assert_called_once()
            backend.rollback.assert_not_called()
            self.assertEqual(result['status'], 'unknown-interrupted')
            self.assertEqual(store.has_unresolved_transactions()[0]['tx_id'], result['tx_id'])
            self.assertEqual(store.get_kv('solve_job')['state'], 'running')

    def test_loss_while_restoring_checkpoint_must_still_record_unknown(self):
        from unittest.mock import Mock
        from omp_platform.tx import compile_transaction_plan, SagaExecutor

        with tempfile.TemporaryDirectory() as tmp:
            store = freeze(Path(tmp))
            spec = store.verify_spec_snapshot_integrity()['spec']
            plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='mesh')
            backend = Mock(backend_name='unit', backend_status='simulated')
            backend.source_checkpoint.return_value = 'empty-owned:before'
            backend.solve_plan.side_effect = ValueError('external_call_failed')
            executor = SagaExecutor(store, backend)
            preview = executor.dry_run(layer='solve', plan=plan)['preview_sha256']
            queue(store, preview)
            owner = store.transition_solve_job('J', 'claim', worker='worker')
            with patch('time.time', return_value=owner['lease_until'] - 10) as clock:
                def expire_during_rollback(checkpoint, *, check):
                    check()
                    clock.return_value = owner['lease_until']
                    return {'verified': True, 'checkpoint_ref': checkpoint}
                backend.rollback.side_effect = expire_during_rollback
                result = executor.execute(idempotency_key='J', layer='solve', plan=plan,
                                          preview_sha256=preview, worker='worker')
            backend.rollback.assert_called_once()
            self.assertEqual(result['status'], 'unknown-interrupted')
            self.assertEqual(store.has_unresolved_transactions()[0]['status'], 'unknown-interrupted')

    def test_stop_during_checkpoint_prevents_the_apply_rpc(self):
        from omp_platform.tx import compile_transaction_plan, SagaExecutor
        from pyfluent_mcp_compat.backends.fake_fluent import FakeFluentBackend

        with tempfile.TemporaryDirectory() as tmp:
            store = freeze(Path(tmp))
            spec = store.verify_spec_snapshot_integrity()['spec']
            plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source='mesh')
            backend = FakeFluentBackend()
            backend.connect()
            save = backend.source_checkpoint

            def checkpoint(tx, *, check):
                ref = save(tx, check=check)
                store.revoke_active_grant(reason='halt after checkpoint')
                return ref
            executor = SagaExecutor(store, backend)
            preview = executor.dry_run(layer='solve', plan=plan)['preview_sha256']
            queue(store, preview)
            store.transition_solve_job('J', 'claim', worker='worker')
            with patch.object(backend, 'source_checkpoint', side_effect=checkpoint) as saved, \
                    patch.object(backend, 'solve_plan', wraps=backend.solve_plan) as solve:
                executor.execute(idempotency_key='J', layer='solve', plan=plan,
                                 preview_sha256=preview, worker='worker')
            saved.assert_called_once()
            solve.assert_not_called()
            self.assertIsNone(store.get_active_grant())
            self.assertEqual(store.list_transactions()[0]['outcome'], 'rollback_verified')

    def test_online_pause_never_revives_expired_owner(self):
        self.store.transition_solve_job('J', 'pause')
        with self.expired, self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
            self.store.transition_solve_job('J', 'resume')
        self.assertEqual(self.store.get_kv('solve_job')['state'], 'paused')
        self.assertEqual(self.store.transition_solve_job('J', 'interrupt')['state'], 'interrupting')

    def test_pid_reuse_blocks_heartbeat_guard_and_new_pending(self):
        guard = SolveGuard(self.store, 'W', self.store.get_active_grant(), {}, 'tx')
        with patch('psutil.Process.create_time', return_value=self.claim['process_start'] + 1):
            for invoke in (lambda: self.store.heartbeat('W'), guard, self.pending):
                with self.subTest(invoke=invoke), self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
                    invoke()
        self.assertFalse(self.store.list_transactions())

    def test_reconcile_cannot_treat_a_damaged_process_identity_as_proof_of_exit(self):
        tx = self.pending(0)
        with self.store._connect(write=True) as db:
            db.execute("UPDATE run_kv SET value_json=json_set(value_json,'$.process_start',NULL) WHERE key='solve_job'")
        with self.assertRaisesRegex(RunStoreError, 'execution_owner_changed|process_identity_unverified'):
            self.store.transition_solve_job('J', 'reconcile')
        self.assertEqual(self.store.get_kv('solve_job')['state'], 'running')
        self.assertEqual(self.store.has_unresolved_transactions()[0]['tx_id'], tx['tx_id'])
        self.assertEqual(self.store.has_unresolved_transactions()[0]['status'], 'pending')
        self.assertEqual(self.store.transition_solve_job('J', 'interrupt')['state'], 'interrupting')

    def test_watch_distinguishes_pid_reuse_before_lease_expiry(self):
        from contextlib import redirect_stdout
        from io import StringIO
        from omp_fluent_mcp.worker import dispatch
        with patch('psutil.Process.create_time', return_value=self.claim['process_start'] + 1), redirect_stdout(StringIO()):
            self.assertEqual(dispatch(self.store.run_dir.parent.parent), 1)
        self.assertEqual(self.store.get_kv('solve_job')['detail'], 'worker_lost_no_replay')
        self.assertFalse(self.store.list_transactions())


    def test_generation_is_not_just_a_retry_counter(self):
        tx = self.pending()
        with self.store._connect(write=True) as conn:
            conn.execute("UPDATE run_kv SET value_json=json_set(value_json,'$.generation',2) WHERE key='solve_job'")
        with self.assertRaisesRegex(RunStoreError, 'owner'):
            self.store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback={})
        with self.assertRaisesRegex(RunStoreError, 'owner'):
            self.store.heartbeat('W')
        self.assertEqual(self.store.has_unresolved_transactions()[0]['status'], 'pending')

    def test_generic_kv_cannot_override_a_claim_or_receipt(self):
        with self.assertRaisesRegex(RunStoreError, 'protected'):
            self.store.set_kv('solve_job', dict(self.claim, worker='hijack'))
        self.assertEqual(self.store.get_kv('solve_job'), self.claim)

    def test_reused_worker_id_cannot_rebind_delayed_heartbeats(self):
        tx = self.pending(0)
        self.store.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back',
                                        checkpoint_ref='empty-owned:' + tx['tx_id'])
        self.store.transition_solve_job('J', 'blocked', worker='W')
        with patch('psutil.Process', side_effect=psutil.NoSuchProcess(1)):
            next_job = self.store.transition_solve_job('J', 'retry', preview_sha256='P')
        self.assertEqual(next_job['instruction_id'], self.claim['instruction_id'])
        with self.assertRaisesRegex(RunStoreError, 'worker_id_reused'):
            self.store.transition_solve_job(next_job['job_id'], 'claim', worker='W')
        fresh = self.store.transition_solve_job(next_job['job_id'], 'claim', worker='new')
        self.assertEqual(fresh['generation'], 2)
        with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
            self.store.heartbeat('W')
        self.assertEqual(self.store.get_kv('solve_job'), fresh)

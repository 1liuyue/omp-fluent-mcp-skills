"""Spawn (also on POSIX), private lock directory, explicit rendezvous and bounded teardown.

Every test reopens SQLite in at least one other process. No process discovers or
launches Fluent. The only forced exits are within this test module's own children.
"""
import json
import multiprocessing
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil

from omp_fluent_mcp.cli_ops import admit_task, handle_solve_run
from omp_platform.jobs.supervision import reserved_workstation_resources, workstation_slot
from omp_platform.project import init_project_run
from omp_platform.project.manager import ProjectError, _project_inputs
from omp_platform.store import RunStore, RunStoreError
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from tests._host_receipts import host_matrix
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._assessment_run import freeze, queue, solve_in
from tests.test_signoff_assessment import PROFILE
from tests.test_task_admission import TaskProject
from tests.test_task_lineage import study_points
from tests.workstation import isolated_workstation
from tests.test_task_resources import receipt


_LIMIT = 35


def _receive(channel):
    if not channel.poll(_LIMIT):
        raise TimeoutError('test child did not reach the expected barrier')
    return channel.recv()


@patch('psutil.cpu_count', new=lambda: 8)
@patch('psutil.virtual_memory', new=lambda: SimpleNamespace(available=32 * 10**9))
def _child(conn, ready, root, run, action, label):
    tempfile.tempdir = str(root)
    isolated_workstation(root).start()  # dedicated spawn process
    store = RunStore(run)

    def rendezvous(**data):
        conn.send(data)
        if _receive(conn) != 'continue':
            raise AssertionError('invalid parent message')

    def crash():
        conn.close()
        os._exit(23)

    from omp_platform.tx.admission import evaluate_admission

    def after_plan(*args, **kwargs):
        plan = evaluate_admission(*args, **kwargs)
        if action == 'read-then-admit':
            rendezvous(read=store.task_identity()['member_id'])
        return plan

    def do():
        if action == 'same-name':
            def after_read(folder):
                inputs = _project_inputs(folder)
                rendezvous(read=label)
                return inputs
            with patch('omp_platform.project.manager._project_inputs', side_effect=after_read):
                try:
                    return init_project_run(store.run_dir.parent.parent, decision=label, run_id='one')
                except ProjectError as exc:
                    return dict(rejected=exc.code)
        if action == 'freeze':
            run = init_project_run(store.run_dir.parent.parent, decision='repeat', run_id=label)
            return RunStore(run['run_dir']).task_identity()
        if action in ('admit', 'read-then-admit'):
            with patch('omp_platform.tx.admission.evaluate_admission', side_effect=after_plan):
                return admit_task(store.run_dir, operation='solve')
        if action == 'stop':
            return store.revoke_active_grant(reason='operator stop', stop_scope=label)
        if action == 'submit':
            active = store.get_active_grant()
            return store.transition_solve_job('J', 'submit', grant_id=(active or {}).get('grant_id') or 'autonomous', preview_sha256='P')
        if action in ('reserved-exit', 'running-exit', 'reserve'):
            with workstation_slot(max_slots=2, reserve_cores=1, reserve_ram_gb=.01):
                meter = store.reserve_execution('solve', 1, 70)
                if action == 'reserve':
                    rendezvous(reserved=meter.seconds, pid=os.getpid())
                    meter.start()
                    return meter.finish('completed')
                if action == 'running-exit':
                    meter.start()
                    (store.run_dir / 'solve/external.marker').write_bytes(b'work issued')
                crash()
        if action == 'slot':
            with workstation_slot(max_slots=2, reserve_cores=1, reserve_ram_gb=.01) as slot:
                rendezvous(slot=slot, pid=os.getpid())
                return dict(released=slot)
        if action == 'terminal-exit':
            solve_in(store, profile=PROFILE, completed=False)
            crash()
        if action == 'workflow-fail':
            solve_in(store, profile=dict(PROFILE, product_version='24.2', dimension=3), converged=False)
            store.append_event(phase='deliver', action='delivery_attempt', target='J', mutating=True,
                               status='failed', detail={'reason_codes': ['report_write_failed']})
            crash()
        if action == 'spawn-point':
            rendezvous(checked=store.task_identity()['study_id'])
            return init_project_run(store.run_dir.parent.parent, run_id='new-point', decision='study work',
                                    task_parent=store.run_dir, relationship='regional_point')
        if action == 'wrong-parent':
            return init_project_run(store.run_dir.parent.parent, run_id='foreign', decision='bad checkpoint',
                                    task_parent=Path(label), relationship='checkpoint')
        if action == 'late':
            return store.heartbeat(label, observation=dict(decision='continue', batch=999))
        job = store.get_kv('solve_job')
        owner = store.transition_solve_job(job['job_id'], 'claim', worker=label)
        if action == 'claim':
            return owner
        if action == 'hold':
            rendezvous(owner=owner)
            return store.heartbeat(label)
        if action == 'pre-connect':
            rendezvous(owner=owner)
            def forbidden(**kwargs):
                raise AssertionError('connection after confirmed stop')
            srv = OmpMcpServer(backend=PyFluentBackend(launcher=forbidden), allowed_roots=[root])
            srv.worker_id = label
            return srv.call_tool('connect', {'run_dir': str(store.run_dir)})
        if action == 'connected':
            rendezvous(owner=owner)
            return store.begin_transaction(idempotency_key='J', layer='solve', preview_sha256='P', worker=label,
                                           request={})
        tx, _ = store.begin_transaction(idempotency_key='J:part:0', layer='solve', preview_sha256='P',
                                        worker=label, request={'segment': 0})
        if action == 'pending-exit':
            crash()
        if action == 'rollback':
            store.finalize_transaction(tx_id=tx['tx_id'], status='rolled_back',
                                       checkpoint_ref='empty-owned:' + tx['tx_id'])
            blocked = store.transition_solve_job('J', 'blocked', worker=label)
            rendezvous(blocked=blocked)
            return blocked
        store.finalize_transaction(tx_id=tx['tx_id'], status='committed',
                                   readback=dict(segment=0, resume_ref='C0', elapsed_s=10, restartable=True))
        if action == 'between':
            rendezvous(tx_id=tx['tx_id'])
            return store.begin_transaction(idempotency_key='J:part:1', layer='solve', preview_sha256='P',
                                           worker=label, request={'segment': 1})
        if action != 'segment-exit':
            raise AssertionError(action)
        crash()

    try:
        conn.send('ready')
        if not ready.wait(_LIMIT):
            raise TimeoutError('start barrier')
        try:
            conn.send(dict(ok=True, result=do()))
        except RunStoreError as exc:
            conn.send(dict(ok=False, reason=str(exc)))
    finally:
        conn.close()


class ExecutionRaces(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.ctx = multiprocessing.get_context('spawn')
        self.enterContext(patch('tempfile.gettempdir', return_value=str(self.root)))
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_MIN_AVAILABLE_RAM_GB='1'))

    def _spawn(self, *operations):
        ready = self.ctx.Event()
        children = []
        for store, op, name in operations:
            parent, child = self.ctx.Pipe()
            proc = self.ctx.Process(target=_child, args=(child, ready, self.root, store.run_dir, op, name))
            proc.start()
            child.close()
            self.addCleanup(self._close, proc, parent)
            children.append((proc, parent))
        for _, conn in children:
            self.assertEqual(_receive(conn), 'ready')
        ready.set()
        return children

    @staticmethod
    def _close(proc, conn):
        if conn.closed:
            return
        if proc.is_alive():
            proc.terminate()
        proc.join(10)
        if proc.is_alive():
            proc.kill()
            proc.join(10)
        proc.close()
        conn.close()

    def _end(self, child, *, crash=False, release=False):
        proc, conn = child
        if release:
            conn.send('continue')
        value = None if crash else _receive(conn)
        proc.join(_LIMIT)
        self.assertEqual(proc.exitcode, 23 if crash else 0)
        self._close(proc, conn)
        return value

    def _crash(self, store, stage):
        child, = self._spawn((store, stage, 'old'))
        self._end(child, crash=True)
        return RunStore(store.run_dir)

    def queued(self):
        store = freeze(self.root)
        queue(store)
        return store

    def test_race01_concurrent_freeze_and_admission_one_root_one_interval(self):
        project = self.project()
        target = RunStore(project / 'runs' / 'unused')
        pair = self._spawn((target, 'freeze', 'one'), (target, 'freeze', 'two'))
        ids = [self._end(c)['result'] for c in pair]
        self.assertEqual(ids[0]['task_id'], ids[1]['task_id'])
        self.assertEqual({x['relationship'] for x in ids}, {'original', 'refreeze'})
        store = RunStore(ids[0]['run_dir'])
        pair = self._spawn((store, 'admit', 'a'), (store, 'admit', 'b'))
        accepted = [self._end(c)['result'] for c in pair]
        self.assertEqual({r['status'] for r in accepted}, {'active'})
        self.assertEqual({r['grant_id'] for r in accepted}, {store.get_active_grant()['grant_id']})
        self.assertIsNone(store.get_kv('solve_job'))

    def test_race01_same_name_cannot_overwrite_first_snapshot_or_enroll_twice(self):
        project = self.project()
        target = RunStore(project / 'runs' / 'one')
        first, second = self._spawn((target, 'same-name', 'winner'), (target, 'same-name', 'late'))
        for child, label in ((first, 'winner'), (second, 'late')):
            self.assertEqual(_receive(child[1]), {'read': label})
        self.assertEqual(self._end(first, release=True)['result']['status'], 'ok')
        before = target.task_identity()
        self.assertEqual(self._end(second, release=True)['result'], {'rejected': 'run_exists'})
        self.assertEqual(RunStore(target.run_dir).task_identity(), before)
        self.assertTrue(target.verify_spec_snapshot_integrity()['ok'])

    def test_race02_revoked_after_plan_before_write_across_two_ledgers(self):
        project = self.project()
        a, b = self.freeze(project), self.freeze(project, 'b')
        admit_task(a.run_dir, operation='solve')
        contender, = self._spawn((b, 'read-then-admit', 'contender'))
        self.assertEqual(_receive(contender[1])['read'], b.task_identity()['member_id'])
        a.revoke_active_grant(reason='halt before admission')
        result = self._end(contender, release=True)
        self.assertEqual(result, dict(ok=False, reason='task_stopped'))
        self.assertIsNone(b.get_active_grant())
        self.assertIsNone(b.get_kv('task_instruction'))

    def test_race03_submit_races_revocation_and_confirmed_stop_always_prevents_claim(self):
        project = self.project()
        a, b = self.freeze(project), self.freeze(project, 'b')
        admit_task(b.run_dir, operation='solve')
        stop, submit = self._spawn((a, 'stop', 'task'), (b, 'submit', 'task'))
        self.assertEqual(self._end(stop)['result']['stop']['state'], 'requested')
        response = self._end(submit)
        job = b.get_kv('solve_job')
        if response['ok']:
            self.assertEqual(job['state'], 'queued')
            with self.assertRaisesRegex(RunStoreError, 'task_stopped'):
                b.transition_solve_job('J', 'claim', worker='late')
        else:
            self.assertEqual(response['reason'], 'task_stopped')
            self.assertIsNone(job)
        self.assertEqual(b.task_status()['stop']['scope'], 'task')
        self.assertFalse(b.list_transactions())

    def test_race04_exactly_one_process_owns_a_job(self):
        store = self.queued()
        children = self._spawn((store, 'claim', 'left'), (store, 'claim', 'right'))
        outcomes = [self._end(c) for c in children]
        winner, = [item['result'] for item in outcomes if item['ok']]
        loser, = [item['reason'] for item in outcomes if not item['ok']]
        self.assertEqual(winner, RunStore(store.run_dir).get_kv('solve_job'))
        self.assertEqual(winner['generation'], 1)
        self.assertIn('claimed', loser)
        with store._connect() as db:
            claims = db.execute("SELECT count(*) FROM events WHERE action='solve_job:claim'").fetchone()[0]
        self.assertEqual(claims, 1)
        receipt('D', claim_events=claims, rejected=loser, **{k: winner[k] for k in
                ('job_id', 'worker', 'pid', 'generation', 'grant_id', 'state')})

    def test_race05_claim_then_stop_before_connect_and_between_connect_and_pending(self):
        project = self.project()
        for action in ('pre-connect', 'connected'):
            with self.subTest(action=action):
                # Independent project generation avoids relying on removal of the prior stop.
                if action == 'connected':
                    project = freeze(self.root / 'next').run_dir.parent.parent
                store = self.freeze(project, action)
                queue(store)
                peer = self.freeze(project, action + '-peer')
                child, = self._spawn((store, action, 'consumer'))
                owner = _receive(child[1])['owner']
                peer.revoke_active_grant(stop_scope='task')
                result = self._end(child, release=True)
                self.assertIn('task_stopped', str(result))
                self.assertEqual(store.get_kv('solve_job'), owner)
                self.assertFalse(store.list_transactions())

    def test_race06_lease_timeout_does_not_authorize_takeover_or_same_name_spoof(self):
        store = self.queued()
        child, = self._spawn((store, 'hold', 'owner'))
        owner = _receive(child[1])['owner']
        self.assertEqual(psutil.Process(owner['pid']).create_time(), owner['process_start'])
        with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
            store.heartbeat('owner')
        with patch('time.time', return_value=owner['lease_until'] + 1):
            with self.assertRaisesRegex(RunStoreError, 'Live owner'):
                store.transition_solve_job('J', 'reconcile')
            with self.assertRaises(RunStoreError):
                store.transition_solve_job('J', 'claim', worker='replacement')
        self.assertEqual(store.get_kv('solve_job'), owner)
        self.assertTrue(self._end(child, release=True)['ok'])

    def test_race07_dead_process_checkpoint_handoff_and_late_old_message(self):
        store = self._crash(self.queued(), 'segment-exit')
        job = store.transition_solve_job('J', 'reconcile')
        self.assertEqual(job['state'], 'resumable')
        store.transition_solve_job('J', 'resume')
        new = store.transition_solve_job('J', 'claim', worker='replacement')
        self.assertEqual((new['generation'], new['resume_tx']), (2, job['last_committed_tx']))
        delayed, = self._spawn((store, 'late', 'old'))
        self.assertEqual(self._end(delayed), dict(ok=False, reason='lost_worker_lease'))
        self.assertEqual(store.get_kv('solve_job'), new)
        self.assertFalse(store.has_unresolved_transactions())

    def test_race07_retry_requires_both_compensation_and_worker_exit(self):
        store = self.queued()
        child, = self._spawn((store, 'rollback', 'retiring'))
        blocked = _receive(child[1])['blocked']
        with self.assertRaisesRegex(RunStoreError, 'still alive'):
            store.transition_solve_job('J', 'retry', preview_sha256='P')
        self.assertEqual(store.get_kv('solve_job'), blocked)
        self.assertEqual(self._end(child, release=True)['result'], blocked)
        queued = store.transition_solve_job('J', 'retry', preview_sha256='P')
        self.assertEqual(queued['grant_id'], blocked['grant_id'])
        self.assertEqual(queued['instruction_id'], blocked['instruction_id'])
        claim = store.transition_solve_job(queued['job_id'], 'claim', worker='successor')
        self.assertEqual(claim['generation'], 2)

    def test_race08_crash_after_pending_freezes_and_does_not_autocompensate(self):
        store = self._crash(self.queued(), 'pending-exit')
        self.assertEqual(store.has_unresolved_transactions()[0]['status'], 'pending')
        job = store.transition_solve_job('J', 'reconcile')
        self.assertEqual(job['state'], 'unknown-interrupted')
        self.assertEqual(store.has_unresolved_transactions()[0]['status'], 'unknown-interrupted')
        with self.assertRaisesRegex(RunStoreError, 'unresolved_or_halted'):
            admit_task(store.run_dir, operation='solve')
        self.assertEqual(len(store.list_transactions()), 1)

    def test_race09_real_terminal_death_before_completion_reopen_without_recompute(self):
        store = self._crash(freeze(self.root), 'terminal-exit')
        original = store.get_kv('solve_job')
        tx, = store.list_transactions()
        self.assertEqual((original['state'], tx['outcome']), ('running', 'committed'))
        result = store.transition_solve_job('J', 'reconcile')
        self.assertEqual((result['state'], result['detail']), ('completed', tx['tx_id']))
        with patch('omp_fluent_mcp.worker.process_job', side_effect=AssertionError('duplicate computation')) as worker:
            response = handle_solve_run(store.run_dir)
        self.assertTrue(response['reopened'])
        self.assertEqual(store.list_transactions(), [tx])
        self.assertEqual(response['assessment']['numerical']['state'], 'accepted')
        self.assertNotEqual(response['assessment']['delivery']['state'], 'complete')
        receipt('E', before=original['state'], after=result['state'], reconciled=result['reconciled'],
                tx_id=tx['tx_id'], transaction=tx['outcome'], reopened=response['reopened'],
                delivery=response['assessment']['delivery']['state'], worker_launches=worker.call_count)

    def test_race10_stop_in_segment_gap_preserves_checkpoint_and_refuses_next_segment(self):
        store = self.queued()
        child, = self._spawn((store, 'between', 'old'))
        transaction = _receive(child[1])['tx_id']
        store.revoke_active_grant()
        self.assertEqual(self._end(child, release=True)['reason'], 'task_stopped')
        self.assertEqual([t['tx_id'] for t in store.list_transactions()], [transaction])
        store.transition_solve_job('J', 'reconcile')
        with self.assertRaises(RunStoreError):
            store.transition_solve_job('J', 'resume')

    def limited(self):
        return RunStore(init_project_run(self.project(), run_id='work', decision='race',
                                         task_budget={'execution_seconds': 100})['run_dir'])

    def test_race11_death_before_start_releases_os_slot_and_only_unissued_reservation(self):
        store = self._crash(self.limited(), 'reserved-exit')
        self.assertFalse((store.run_dir / 'solve/external.marker').exists())
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)
        with workstation_slot(max_slots=1, reserve_cores=1, reserve_ram_gb=.01) as slot:
            self.assertEqual(slot, 0)
            with store.reserve_execution('retry', 1, 100):
                self.assertEqual(store.task_usage()['remaining']['execution_seconds'], 0)
        self.assertEqual(store.task_usage()['attempts'], 1)
        self.assertEqual(store.task_usage()['reserved']['core_seconds'], 0)

    def test_race12_death_after_external_execution_blocks_false_refund(self):
        store = self._crash(self.limited(), 'running-exit')
        self.assertTrue((store.run_dir / 'solve/external.marker').exists())
        usage = store.task_usage()
        self.assertEqual(usage['state'], 'unproven')
        self.assertEqual(len(usage['uncertain_attempts']), 1)
        self.assertIsNone(usage['used']['execution_seconds'])
        self.assertIsNone(usage['remaining']['execution_seconds'])
        with self.assertRaisesRegex(RunStoreError, 'task_usage_unproven'):
            admit_task(store.run_dir, operation='solve')
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_race13_two_runs_cannot_both_claim_the_last_seconds(self):
        a = self.limited()
        b = self.freeze(a.run_dir.parent.parent, 'peer')
        contenders = self._spawn((a, 'reserve', 'one'), (b, 'reserve', 'two'))
        outcomes = [_receive(c[1]) for c in contenders]
        self.assertEqual(sum(1 for v in outcomes if 'reserved' in v), 1, outcomes)
        rejected, = [v for v in outcomes if 'reason' in v]
        self.assertEqual(rejected['reason'], 'insufficient_task_budget')
        self.assertEqual(b.task_usage()['remaining']['execution_seconds'], 30)
        for child, value in zip(contenders, outcomes):
            if 'reserved' in value:
                self.assertTrue(self._end(child, release=True)['ok'])
            else:
                child[0].join(_LIMIT)
                self.assertEqual(child[0].exitcode, 0)
                self._close(*child)
        self.assertEqual(a.task_usage()['attempts'], 1)
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_race13_multislot_accounts_for_both_processes_and_releases_independently(self):
        self.enterContext(patch('psutil.cpu_count', return_value=8))
        self.enterContext(patch('psutil.virtual_memory', return_value=SimpleNamespace(available=32 * 10**9)))
        root = self.limited()
        left, right = self._spawn((root, 'slot', 'one'), (root, 'slot', 'two'))
        self.assertEqual({_receive(c[1])['slot'] for c in (left, right)}, {0, 1})
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 2)
        with self.assertRaisesRegex(RunStoreError, 'workstation_busy'):
            with workstation_slot(max_slots=2):
                self.fail('third slot')
        self.assertTrue(self._end(left, release=True)['ok'])
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 1)
        self.assertTrue(self._end(right, release=True)['ok'])
        self.assertEqual(reserved_workstation_resources()['reserved_cores'], 0)

    def test_race14_point_stop_is_local_then_task_stop_prevents_new_point_publication(self):
        root, a, b = study_points(self.project())
        child, = self._spawn((a, 'stop', 'point'))
        self.assertEqual(self._end(child)['result']['stop']['scope'], 'point')
        with self.assertRaisesRegex(RunStoreError, 'point_stopped'):
            admit_task(a.run_dir, operation='solve')
        self.assertEqual(admit_task(b.run_dir, operation='solve')['status'], 'active')
        child, = self._spawn((root, 'spawn-point', 'late'))
        self.assertEqual(_receive(child[1])['checked'], b.task_identity()['study_id'])
        root.revoke_active_grant(stop_scope='task')
        self.assertEqual(self._end(child, release=True), dict(ok=False, reason='task_stopped'))
        self.assertFalse((root.run_dir.parent / 'new-point/.evidence/state.db').exists())
        with self.assertRaisesRegex(RunStoreError, 'task_stopped'):
            admit_task(b.run_dir, operation='solve')

    def test_race16_mesh_handoff_survives_process_switch_but_not_a_stop(self):
        project = self.mesh_project()
        store = self.freeze(project)
        mesh = admit_task(store.run_dir, operation='mesh')
        self.accepted_mesh(store)
        job = self.cli('solve', 'submit', store.run_dir)['job']
        child, = self._spawn((store, 'claim', 'new-process'))
        owner = self._end(child)['result']
        self.assertEqual(owner['grant_id'], job['grant_id'])
        stopped = store.revoke_active_grant(reason='stop active instruction', stop_scope='task')
        next_run = self.freeze(project, 'refreeze')
        blocked, = self._spawn((next_run, 'admit', 'retry'))
        result = self._end(blocked)
        self.assertEqual(result, dict(ok=False, reason='task_stopped'))
        self.assertIsNone(next_run.get_kv('solve_job'))

    def test_race17_foreign_parent_cannot_attach_an_unrelated_checkpoint(self):
        primary = self.freeze(self.project())
        outsider = freeze(self.root / 'unrelated')
        child, = self._spawn((primary, 'wrong-parent', str(outsider.run_dir)))
        self.assertEqual(self._end(child), dict(ok=False, reason='task_parent_outside_project'))
        self.assertFalse((primary.run_dir.parent / 'foreign/.evidence/state.db').exists())

    def test_race18_read_and_preview_concurrent_with_worker_do_not_renew_or_charge(self):
        store = self.freeze(self.project())
        job = self.cli('solve', 'submit', store.run_dir)['job']
        child, = self._spawn((store, 'hold', 'active'))
        claim = _receive(child[1])['owner']
        server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])
        def snapshot():
            with store._connect() as db:
                return [list(map(tuple, db.execute('SELECT * FROM ' + t)))
                        for t in ('events', 'run_kv', 'transactions', 'grants', 'run_meta')]
        before = snapshot()
        status = server.call_tool('run_status', dict(run_dir=str(store.run_dir)))
        self.assertEqual(status['solve_job'], claim)
        self.assertEqual(status['task']['budget']['attempts'], 0)
        self.assertEqual(admit_task(store.run_dir, operation='solve', check_only=True)['grant_id'], job['grant_id'])
        self.assertEqual(snapshot(), before)
        self.assertTrue(self._end(child, release=True)['ok'])

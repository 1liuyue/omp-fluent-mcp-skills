"""Child creation failures must not be confused with loss of a published member."""
from contextlib import closing
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli_ops import admit_task
from omp_platform.project import ProjectError, init_project_run
from omp_platform.store import RunStore, RunStoreError, sha256_file
from tests.test_task_admission import TaskProject
from tests.workstation import isolated_workstation
from tests.test_task_lineage import study_points


def _creator(project, coordination, boundary, sender, barrier):
    """Use actual SQLite commits. Terminate only this spawned creator at the designated cut."""
    tempfile.tempdir = str(coordination)
    isolated_workstation(coordination).start()  # dedicated spawn process
    connect = sqlite3.connect

    def traced(path, *args, **kwargs):
        db = connect(path, *args, **kwargs)
        if Path(path).parts[-3:] == ('child', '.evidence', 'state.db'):
            def inspect(sql):
                if boundary == 'birth' and 'INSERT INTO events' in sql:
                    sender.send(str(path))
                    sender.close()
                    os._exit(17)
            db.set_trace_callback(inspect)
        return db

    initialize = RunStore.init_run

    def init(store, **kwargs):
        if boundary == 'registered':
            sender.send(str(store.db_path))
            sender.close()
            os._exit(16)
        meta = initialize(store, **kwargs)
        if boundary == 'committed':
            sender.send(str(store.db_path))
            sender.close()
            os._exit(18)
        return meta

    rename = Path.rename

    def move(path, target):
        result = rename(path, target)
        if boundary == 'renamed' and target == project / 'runs' / 'child':
            sender.send(str(target))
            sender.close()
            os._exit(20)
        return result

    with (patch.object(sqlite3, 'connect', traced), patch.object(RunStore, 'init_run', init),
          patch.object(Path, 'rename', move)):
        if barrier:
            barrier.wait(timeout=15)
        try:
            created = init_project_run(project, decision='execute frozen task', run_id='child')
        except ProjectError as exc:
            sender.send(exc.code)
        else:
            store = RunStore(created['run_dir'])
            if barrier:
                with patch('omp_platform.store._usage._clock', side_effect=[(1000., 0.), (1010., 10.)]):
                    meter = store.reserve_execution('solve', 2, 10).start()
                    meter.finish('completed')
            sender.send(store.task_identity()['member_id'])
        finally:
            sender.close()


class MemberPublication(TaskProject, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('tempfile.gettempdir', return_value=str(self.root)))
        self.project_dir = self.project()
        created = init_project_run(self.project_dir, run_id='parent', decision='bounded',
                                   task_budget={'execution_seconds': 3600})
        self.parent = RunStore(created['run_dir'])
        self.child = RunStore(self.project_dir / 'runs' / 'child')
        self.ctx = multiprocessing.get_context('spawn')

    def _spawn(self, boundary, barrier=None):
        receiver, sender = self.ctx.Pipe(duplex=False)
        proc = self.ctx.Process(target=_creator, args=(self.project_dir, self.root, boundary, sender, barrier))
        proc.start()
        sender.close()

        def cleanup():
            receiver.close()
            if proc.is_alive():
                proc.kill()
            proc.join(timeout=10)
            self.assertFalse(proc.is_alive())
            proc.close()

        self.addCleanup(cleanup)
        return proc, receiver

    def _receive(self, handle, expected=0):
        proc, receiver = handle
        self.assertTrue(receiver.poll(20), 'creator failed to reach requested boundary')
        message = receiver.recv()
        proc.join(timeout=10)
        self.assertEqual(proc.exitcode, expected)
        return message

    def _registry(self, prefix):
        with self.parent.read_snapshot() as reader, reader._connect() as db:
            return {key.split(':')[1]: json.loads(value) for key, value in
                    db.execute('SELECT key,value_json FROM run_kv WHERE key GLOB ?', (prefix + ':*',))}

    def test_close16_abort_before_root_commit_does_not_create_an_intent(self):
        from omp_platform.store import _lineage
        write = _lineage.put
        def fail(conn, key, value):
            write(conn, key, value)
            if key.startswith('task_pending:'):
                raise OSError('abort inside parent transaction')
        before = self.parent.task_usage()
        with patch.object(_lineage, 'put', fail), self.assertRaisesRegex(OSError, 'abort inside parent'):
            self.freeze(self.project_dir, 'child')
        self.assertFalse(self.child.run_dir.exists())
        self.assertEqual(self.parent.task_usage(), before)
        self.assertFalse(self._registry('task_pending'))
        self.assertFalse(self._registry('task_member'))
        retry = self.freeze(self.project_dir, 'child')
        self.assertEqual(retry.task_identity()['task_id'], before['task_id'])
        self.assertEqual(retry.task_usage(), before)

    def test_close21_a_replacement_cannot_claim_legacy_rights(self):
        child = self.freeze(self.project_dir, 'child')
        original = child.task_identity()
        meta = child.get_run_meta()
        child.evidence_dir.rename(self.root / 'old-evidence')
        # The path and snapshot are byte-identical. An unbound db at that name is not historical.
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            child.init_run(decision=meta['decision'], spec_sha256=meta['spec_sha256'],
                           snapshot_file_sha256=original['snapshot_sha256'])
            admit_task(child.run_dir, operation='solve')
        if child.db_path.exists():
            self.assertFalse(child.has_activated_grant())
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            self.parent.reserve_execution('mesh', 2, 30)


    def test_close16_abort_before_birth_does_not_disable_parent(self):
        before = self.parent.native_check_usage(task=True)
        with patch.object(RunStore, 'init_run', side_effect=OSError('interrupted before birth')):
            with self.assertRaisesRegex(OSError, 'interrupted before birth'):
                self.freeze(self.project_dir, 'child')
        parent = RunStore(self.parent.run_dir)
        self.assertEqual(parent.native_check_usage(task=True), before)
        self.assertEqual(admit_task(parent.run_dir, operation='solve')['status'], 'active')
        self.assertIsNone(parent.get_kv('solve_job'))

    def test_close16_process_dies_after_registration(self):
        before = self.parent.task_usage()
        db = Path(self._receive(self._spawn('registered'), 16))
        self.assertFalse(db.exists())
        self.assertEqual(len(self._registry('task_pending')), 1)
        self.assertEqual(self._registry('task_member'), {})
        self.assertEqual(RunStore(self.parent.run_dir).task_usage(), before)
        self.assertEqual(self.parent.native_check_usage(task=True)['checks'], 0)
        self.assertEqual(admit_task(self.parent.run_dir, operation='solve')['status'], 'active')
        self.assertEqual(self.parent.task_usage()['attempts'], 0)

    def test_close17_death_inside_birth_transaction(self):
        db = Path(self._receive(self._spawn('birth'), 17))
        self.assertTrue(db.is_file())
        with closing(sqlite3.connect(db.as_uri() + '?mode=ro', uri=True)) as conn:
            # The schema and birth record are committed atomically.
            self.assertEqual(conn.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(conn.execute("SELECT count(*) FROM sqlite_master WHERE name='run_meta'").fetchone()[0], 0)
        with self.assertRaises(RunStoreError):
            RunStore(db.parent.parent).reserve_execution('solve', 1, 30)
        self.assertEqual(self.parent.native_check_usage(task=True)['checks'], 0)
        retry = self.freeze(self.project_dir, 'child')
        self.assertEqual(retry.task_identity()['task_id'], self.parent.task_identity()['task_id'])
        self.assertEqual(retry.task_usage()['attempts'], 0)
        self.assertFalse(retry.has_activated_grant())

    def test_close18_birth_alone_does_not_publish_a_member(self):
        db = Path(self._receive(self._spawn('committed'), 18))
        born = RunStore(db.parent.parent)
        identity = born.get_kv('task_lineage')
        self.assertEqual(identity['task_id'], self.parent.task_identity()['task_id'])
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            born.reserve_execution('solve', 1, 30)
        self.assertFalse(born.has_activated_grant())
        self.assertEqual(self.parent.task_usage()['attempts'], 0)
        retry = self.freeze(self.project_dir, 'child')
        self.assertEqual(retry.task_identity()['member_id'], identity['member_id'])
        self.assertEqual(set(self._registry('task_member')), {identity['member_id']})
        self.assertEqual(self._registry('task_pending'), {})
        self.assertEqual(retry.task_usage()['remaining']['execution_seconds'], 3600)
        self.assertEqual(admit_task(retry.run_dir, operation='solve')['status'], 'active')
        # Even a byte-identical abandoned snapshot belongs to a different birth.
        self.assertNotEqual(identity, retry.task_identity())
        retry.run_dir.rename(self.root / 'active')
        born.run_dir.rename(retry.run_dir)
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            self.parent.task_usage()

    def test_close18_study_creation_retries_control_and_design_point(self):
        from omp_platform.project import manager

        publish = manager.publish_member
        for relationship in ('study', 'design_point'):
            def interrupt(store, binding):
                if binding['relationship'] == relationship:
                    raise OSError('before promotion')
                publish(store, binding)

            with patch.object(manager, 'publish_member', interrupt), self.assertRaisesRegex(OSError, 'before promotion'):
                study_points(self.project_dir)
            self.assertEqual(self.parent.task_usage()['attempts'], 0)
        control, a, b = study_points(self.project_dir)
        self.assertEqual(len(self._registry('task_member')), 3)
        for run in (control, a, b):
            self.assertEqual(run.task_identity()['study_id'], control.task_identity()['member_id'])
        self.assertEqual(a.task_usage()['limits'], {'execution_seconds': 3600})

    def test_close20_recover_after_rename_without_resetting_or_overwriting(self):
        self._receive(self._spawn('renamed'), 20)
        original = self.child.get_kv('task_lineage')
        snapshot = self.child.run_dir / 'input/spec-snapshot.json'
        pin = sha256_file(snapshot)
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            admit_task(self.child.run_dir, operation='solve')
        self.assertFalse(self.child.has_activated_grant())
        with self.assertRaises(ProjectError):
            init_project_run(self.project_dir, decision='another request', run_id='child')
        sibling = self.freeze(self.project_dir, 'other')
        self.assertEqual(sibling.task_identity()['task_id'], original['task_id'])
        with patch('omp_platform.store._usage._clock', side_effect=[(1000., 0.), (1100., 100.)]):
            sibling.reserve_execution('mesh', 2, 100).start().finish('completed')
        recovered = self.freeze(self.project_dir, 'child')
        self.assertEqual(recovered.task_identity(), original)
        self.assertEqual(sha256_file(snapshot), pin)
        self.assertEqual(recovered.task_usage()['remaining']['execution_seconds'], 3500)
        with self.assertRaises(ProjectError):
            self.freeze(self.project_dir, 'child')
        self.assertEqual(len(self._registry('task_member')), 2)
        self.assertEqual(self.parent.task_usage()['attempts'], 1)

    def test_close21_missing_damaged_or_replaced_paid_member_fails_closed(self):
        child = self.freeze(self.project_dir, 'child')
        with patch('omp_platform.store._usage._clock', side_effect=[(1000., 0.), (1120., 120.)]):
            child.reserve_execution('mesh', 2, 120).start().finish('completed')
        self.assertEqual(self.parent.task_usage()['remaining']['execution_seconds'], 3480)
        moved = self.root / 'detached'
        child.run_dir.rename(moved)
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            self.freeze(self.project_dir, 'child')
        self.assertFalse(child.run_dir.exists())
        for damage in ('missing', 'corrupt', 'substituted'):
            with self.subTest(damage=damage):
                if damage == 'corrupt':
                    child.evidence_dir.mkdir(parents=True)
                    child.db_path.write_bytes(b'invalid sqlite')
                if damage == 'substituted':
                    child.db_path.unlink()
                    child.init_run(decision='new unrelated run')
                parent = RunStore(self.parent.run_dir)
                for check in (parent.task_usage, lambda: parent.native_check_usage(task=True),
                              lambda: admit_task(parent.run_dir, operation='solve'),
                              lambda: parent.reserve_execution('solve', 2, 10)):
                    with self.assertRaisesRegex(RunStoreError, 'task_identity'):
                        check()
                self.assertFalse(parent.has_activated_grant())
        child.run_dir.rename(self.root / 'substitute')
        # An unavailable sibling must not prevent the known root from recording a stop.
        self.parent.revoke_active_grant(reason='withdraw', stop_scope='task')
        moved.rename(child.run_dir)
        self.assertEqual(self.parent.task_usage()['remaining']['execution_seconds'], 3480)
        with self.assertRaisesRegex(RunStoreError, 'task_stopped'):
            admit_task(child.run_dir, operation='solve')

    def test_close21_different_physics_cannot_reuse_a_lost_member_name(self):
        child = self.freeze(self.project_dir, 'child')
        child.run_dir.rename(self.root / 'lost')
        project_file = self.project_dir / 'project.json'
        spec = json.loads(project_file.read_bytes())
        spec['boundaries']['air_inlet']['values']['velocity_m_s'] = .75
        project_file.write_text(json.dumps(spec), encoding='utf-8')
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            self.freeze(self.project_dir, 'child')
        self.assertFalse(child.run_dir.exists())
        other = self.freeze(self.project_dir, 'unrelated')
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            init_project_run(self.project_dir, decision='new branch', run_id='child',
                             task_parent=other.run_dir, relationship='continuation')
        self.assertFalse(child.run_dir.exists())

    def test_close21_damaged_pending_is_not_silently_replaced(self):
        with patch.object(RunStore, 'init_run', side_effect=OSError('before birth')):
            with self.assertRaisesRegex(OSError, 'before birth'):
                self.freeze(self.project_dir, 'child')
        (member, intent), = self._registry('task_pending').items()
        incomplete = {k: intent[k] for k in ('pin', 'run_dir', 'family')}
        for damaged in (incomplete, dict(intent, pin='0' * 64), dict(intent, run_dir=str(self.root)), None):
            with self.subTest(damaged=damaged):
                with self.parent._connect(write=True) as db:
                    db.execute('UPDATE run_kv SET value_json=? WHERE key=?',
                               (json.dumps(damaged), 'task_pending:' + member))
                with self.assertRaisesRegex(RunStoreError, 'task_identity'):
                    self.freeze(self.project_dir, 'child')
                with self.assertRaisesRegex(RunStoreError, 'task_identity'):
                    self.parent.task_usage()
                self.assertEqual(self._registry('task_pending'), {member: damaged})
                self.assertEqual(self._registry('task_member'), {})
                self.assertFalse(self.child.run_dir.exists())

    def test_close21_missing_publication_receipt_is_not_a_pending_enrollment(self):
        child = self.freeze(self.project_dir, 'child')
        with self.parent._connect(write=True) as db:
            db.execute("DELETE FROM run_kv WHERE key GLOB 'task_member:*'")
        for run in (self.parent, child):
            with self.assertRaisesRegex(RunStoreError, 'task_identity_conflict'):
                run.task_usage()
        with self.assertRaises(ProjectError):
            self.freeze(self.project_dir, 'child')
        self.assertFalse(self._registry('task_pending'))

    def test_close21_new_database_cannot_replay_a_published_birth(self):
        child = self.freeze(self.project_dir, 'child')
        original = child.task_identity()
        meta = child.get_run_meta()
        child.evidence_dir.rename(self.root / 'old-evidence')
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            child.init_run(decision=meta['decision'], spec_sha256=meta['spec_sha256'],
                           snapshot_file_sha256=original['snapshot_sha256'], lineage=original)
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            self.parent.task_usage()

    def test_close22_two_creators_recover_one_member_and_charge_once(self):
        self._receive(self._spawn('registered'), 16)
        member_id, = self._registry('task_pending')
        barrier = self.ctx.Barrier(2)
        pair = [self._spawn('retry', barrier) for _ in range(2)]
        self.assertCountEqual([self._receive(worker) for worker in pair], [member_id, 'run_exists'])
        self.assertEqual(set(self._registry('task_member')), {member_id})
        self.assertEqual(self._registry('task_pending'), {})
        self.assertEqual(self.child.task_identity()['member_id'], member_id)
        usage = RunStore(self.parent.run_dir).task_usage()
        self.assertEqual((usage['attempts'], usage['used']['core_seconds']), (1, 20))
        self.assertEqual(usage['remaining']['execution_seconds'], 3590)
        self.assertEqual(usage['reserved']['core_seconds'], 0)

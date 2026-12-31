"""Publication failures are judged through re-opened ledgers and consumers, not handler counters."""
from contextlib import contextmanager
from unittest.mock import patch
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import unittest

from omp_platform.store import RunStore, RunStoreError
from omp_platform.project.artifact_view import ArtifactView
from omp_platform.post.report import build_offline_report
from omp_platform.security.paths import file_stamp
from omp_platform.store._publication import Publication, PublicationUncertain
from tests._assessment_run import final_files, freeze, queue, solve


@contextmanager
def same_tick(path):
    """Freeze only ChangeTime for this file, including across a real rename."""
    original = file_stamp(path)

    def observed(candidate, *, exclusive=False):
        current = file_stamp(candidate, exclusive=exclusive)
        if current[:2] == original[:2]:
            return (*current[:-1], original[-1])
        return current

    with patch('omp_platform.store._publish_files.file_stamp', observed):
        yield


def edit_case(path):
    old = path.stat()
    path.write_bytes(b'edit')
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))


class PublicationSafety(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(temp).resolve()
        self.run = self.root / 'run'
        self.store = RunStore(self.run)
        self.store.init_run(decision='isolate publications')

    def test_pub14_generic_kv_cannot_manufacture_publication_or_execution_facts(self):
        for key in ['artifact_group:solution:forged', 'artifact_pending', 'projection_receipt',
                    'spec_snapshot_sha256', 'boundary_areas', 'recovery_state_ext', 'solve_job',
                    'study', 'regional_study', 'study_batch_approval']:
            with self.subTest(key=key):
                with self.assertRaisesRegex(RunStoreError, 'protected_'):
                    self.store.set_kv(key, {'producer': 'cfd_transaction'})
                self.assertIsNone(RunStore(self.run).get_kv(key))

    def test_pub35_case_collision_and_privileged_registration(self):
        path = self.run / 'result/audit.txt'
        path.write_bytes(b'first')
        self.store.register_artifact(path=path, role='note', producer='local')
        other = path.with_name('AUDIT.TXT')
        if not other.exists():
            other.write_bytes(b'shadow')
        with self.assertRaises(RunStoreError):
            self.store.register_artifact(path=other, role='second', producer='local')
        with self.assertRaises(RunStoreError):
            self.store.register_artifact(path=self.store.db_path, role='final_case', producer='other')
        self.assertEqual([a['role'] for a in self.store.list_artifacts()], ['note'])

    def test_pub29_dirty_metadata_read_is_observational(self):
        (self.run / 'run.json').unlink()
        with self.store._connect(write=True) as db:
            db.execute('UPDATE run_meta SET projection_dirty=1')
        self.assertTrue(RunStore(self.run).get_run_meta()['projection_dirty'])
        self.assertFalse((self.run / 'run.json').exists())

    def test_pub03_same_length_candidate_changed_after_digest_even_with_original_mtime(self):
        with Publication(self.store, 'external', 'test-import') as pub:
            path = pub.stage / 'source.cas.h5'
            path.write_bytes(b'case')
            old = path.stat()
            pub.add('solve/final/final.cas.h5', 'final_case', path=path)
            path.write_bytes(b'edit')
            os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
            with self.assertRaisesRegex(RunStoreError, 'changed'):
                pub.commit()
        self.assertFalse(RunStore(self.run).list_artifacts())
        self.assertFalse((self.run / 'solve/final/final.cas.h5').exists())

    def test_pub03_same_tick_edit_before_prepare_rejects_staged_and_in_place_files(self):
        rel = 'solve/final/final.cas.h5'
        for in_place in (False, True):
            store = RunStore(self.root / ('in-place' if in_place else 'staged'))
            store.init_run(decision='test same-tick change')
            dest = store.run_dir / rel
            with self.subTest(in_place=in_place), Publication(store, 'external', 'test') as pub:
                source = dest if in_place else pub.stage / 'file'
                source.write_bytes(b'case')
                with same_tick(source):
                    pub.add(rel, 'final_case', path=source)
                    edit_case(source)
                    with self.assertRaisesRegex(RunStoreError, 'changed'):
                        pub.commit()
                reopened = RunStore(store.run_dir)
                self.assertFalse(reopened.list_artifacts())
                self.assertIsNone(reopened.get_kv('artifact_pending'))
                if in_place:
                    self.assertEqual(dest.read_bytes(), b'edit')
                else:
                    self.assertFalse(dest.exists())

    def test_pub03_same_tick_edit_after_prepare_rolls_back_earlier_move(self):
        with Publication(self.store, 'external', 'test') as pub:
            data, case = pub.stage / 'data', pub.stage / 'case'
            data.write_bytes(b'data')
            case.write_bytes(b'case')
            pub.add('solve/final/final.dat.h5', 'final_data', path=data)
            with same_tick(case):
                pub.add('solve/final/final.cas.h5', 'final_case', path=case)
                pub.guard = lambda: edit_case(case)
                with self.assertRaisesRegex(RunStoreError, 'changed'):
                    pub.commit()
        reopened = RunStore(self.run)
        self.assertFalse(reopened.list_artifacts())
        self.assertIsNone(reopened.get_kv('artifact_pending'))
        self.assertFalse(any((self.run / 'solve/final').iterdir()))

    def test_pub03_same_tick_edit_on_replace_preserves_recovery_conflict(self):
        rel = 'solve/final/final.cas.h5'
        dest = self.run / rel
        replace = os.replace

        def replace_and_edit(source, target):
            replace(source, target)
            if target == dest:
                edit_case(dest)

        with Publication(self.store, 'external', 'test') as pub:
            source = pub.stage / 'file'
            source.write_bytes(b'case')
            with same_tick(source), patch.object(os, 'replace', replace_and_edit):
                item = pub.add(rel, 'final_case', path=source)
                with self.assertRaises(PublicationUncertain) as error:
                    pub.commit()
        self.assertIn('publication_recovery_conflict', str(error.exception.__cause__))
        reopened = RunStore(self.run)
        self.assertFalse(reopened.list_artifacts())
        self.assertEqual(dest.read_bytes(), b'edit')
        pending = reopened.get_kv('artifact_pending')
        self.assertEqual(pending['plan']['moves'][0]['sha256'], item['sha256'])

    def test_pub03_same_tick_in_place_edit_at_commit_prevents_registration(self):
        rel = 'solve/final/final.cas.h5'
        dest = self.run / rel
        dest.write_bytes(b'case')
        with Publication(self.store, 'external', 'test') as pub, same_tick(dest):
            pub.add(rel, 'final_case', path=dest)
            pub.installed_guard = lambda: edit_case(dest)
            with self.assertRaisesRegex(RunStoreError, 'changed'):
                pub.commit()
        reopened = RunStore(self.run)
        self.assertFalse(reopened.list_artifacts())
        self.assertIsNone(reopened.get_kv('artifact_pending'))
        self.assertEqual(dest.read_bytes(), b'edit')

    def test_pub03_duplicate_cannot_confirm_a_same_tick_edit_to_the_destination(self):
        rel = 'solve/final/final.cas.h5'
        dest = self.run / rel
        dest.write_bytes(b'case')
        with Publication(self.store, 'external', 'test') as pub:
            pub.add(rel, 'final_case', path=dest)
            pub.commit()
        original = RunStore(self.run).list_artifacts()
        self.assertEqual(len(original), 1)
        with Publication(self.store, 'external', 'test') as pub, same_tick(dest):
            source = pub.stage / 'file'
            source.write_bytes(b'case')
            pub.add(rel, 'final_case', path=source)
            pub.guard = lambda: edit_case(dest)
            with self.assertRaisesRegex(RunStoreError, 'changed'):
                pub.commit()
        reopened = RunStore(self.run)
        self.assertEqual(reopened.list_artifacts(), original)
        self.assertIsNone(reopened.get_kv('artifact_pending'))
        self.assertEqual(dest.read_bytes(), b'edit')

    def test_pub03_new_candidate_does_not_adopt_replaced_final_before_commit(self):
        store = solve(self.root / 'claimed')
        path = store.run_dir / 'solve/final/final.dat.h5'
        with self.assertRaisesRegex(RunStoreError, 'protected_final'):
            store.register_artifact(path=path, role='transcript', producer='external')
        self.assertTrue(ArtifactView(store.run_dir).verify_final_integrity()['controlled'])

    def test_pub08_post_commit_acknowledgement_loss_preserves_exactly_one_group(self):
        real = self.store._connect
        @contextmanager
        def acknowledge(*, write=False):
            with real(write=write) as conn:
                yield conn
                lose = write and bool(conn.execute("SELECT 1 FROM events WHERE phase='publication'").fetchone())
            if lose:
                raise sqlite3.OperationalError('lost COMMIT acknowledgement')
        with Publication(self.store, 'external', 'test') as pub:
            path = pub.stage / 'file'
            path.write_bytes(b'case')
            pub.add('solve/final/final.cas.h5', 'final_case', path=path)
            with patch.object(self.store, '_connect', acknowledge):
                pub.commit()
        self.assertEqual(ArtifactView(self.run).verify_final_integrity()['origin'], 'external')
        with real() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE phase='publication'").fetchone()[0], 1)

    def test_pub10_revoke_and_stop_after_generation_never_install_candidate(self):
        for scope in ('task', None):
            with self.subTest(scope=scope):
                store = solve(self.root / (scope or 'revoke'))
                with Publication(store, 'report', 'omp_platform.post.report') as pub:
                    path = pub.stage / 'issued'
                    path.write_bytes(b'candidate')
                    pub.add('result/report.md', 'report', path=path)
                    store.revoke_active_grant(reason='halt', stop_scope=scope)
                    with self.assertRaisesRegex(RunStoreError, 'owner_changed|stopped'):
                        pub.commit()
                self.assertFalse((store.run_dir / 'result/report.md').exists())
                self.assertTrue(ArtifactView(store.run_dir).verify_final_integrity()['controlled'])

    def test_pub10_lost_lease_inside_terminal_registration_preserves_pending(self):
        from omp_platform.store._publication import solution_origin, solution_stage
        store = freeze(self.root / 'claim')
        queue(store)
        store.transition_solve_job('J', 'claim', worker='W')
        tx, _ = store.begin_transaction(layer='solve', worker='W', preview_sha256='P', idempotency_key='J',
                                        request={'patch': {'solve_spec': True}})
        output = final_files(store)
        folder = solution_stage(store, tx['tx_id'])
        folder.parent.mkdir(parents=True)
        (store.run_dir / 'solve/final').rename(folder)
        receipt = folder / 'reload-receipt.json'
        receipt.write_text(json.dumps(dict(json.loads(receipt.read_bytes()), publication_origin=solution_origin(store, tx['tx_id']))))
        with store._connect(write=True) as db:
            db.execute("""CREATE TRIGGER lose_lease AFTER INSERT ON artifacts WHEN NEW.role='final_data'
                          BEGIN UPDATE run_kv SET value_json=json_set(value_json,'$.lease_until',0) WHERE key='solve_job'; END""")
        with self.assertRaisesRegex(RunStoreError, 'lost_worker_lease'):
            store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback=output)
        self.assertFalse(store.list_artifacts())
        self.assertEqual(RunStore(store.run_dir).has_unresolved_transactions()[0]['tx_id'], tx['tx_id'])
        self.assertFalse(any((store.run_dir / 'solve/final').iterdir()))
        self.assertFalse(store.has_committed_solution())

    def test_pub35_traversal_and_aliases_are_rejected_before_creation(self):
        with Publication(self.store, 'external', 'test') as pub:
            file = pub.stage / 'file'
            file.write_bytes(b'source')
            for rel in ('../escape', '/absolute', 'solve/final/../secret', 'solve/final/a:ads', 'solve/final/NUL.cas',
                        'solve/final/file.', 'solve\\final\\odd', 'solve/final//ghost', 'inputs/source.cas'):
                with self.subTest(rel=rel), self.assertRaises((RunStoreError, ValueError)):
                    pub.add(rel, 'final_case', path=file)
        self.assertFalse(self.store.list_artifacts())
        self.assertFalse((self.root / 'escape').exists())

    def test_pub35_ledger_directory_redirect_is_not_a_new_or_existing_run(self):
        alternate = self.root / 'other-run'
        alternate.mkdir()
        link = alternate / '.evidence'
        redirected = RunStore(alternate)
        if os.name == 'nt':
            subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(link), str(self.run / '.evidence')],
                           check=True, capture_output=True, timeout=10)
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(self.run / '.evidence', target_is_directory=True)
            self.addCleanup(link.unlink)
        with self.assertRaisesRegex(RunStoreError, 'unsafe_ledger'):
            redirected.append_event(phase='test', action='intrusion', target='other', mutating=True, status='bad')
        with self.assertRaisesRegex(RunStoreError, 'unsafe_ledger'), RunStore(alternate).read_snapshot():
            self.fail('redirected read')
        with self.store._connect() as db:
            self.assertFalse(db.execute("SELECT 1 FROM events WHERE action='intrusion'").fetchone())

    def test_pub35_reparse_or_symlink_swap_cannot_redirect_installation(self):
        outside = self.root / 'other'
        outside.mkdir()
        link = self.run / 'solve/final'
        with Publication(self.store, 'external', 'test') as pub:
            file = pub.stage / 'file'
            file.write_bytes(b'source')
            pub.add('solve/final/final.cas.h5', 'final_case', path=file)
            link.rmdir()
            if os.name == 'nt':
                subprocess.run(['cmd.exe', '/d', '/c', 'mklink', '/J', str(link), str(outside)], check=True,
                               capture_output=True, timeout=10)
                self.addCleanup(link.rmdir)
            else:
                link.symlink_to(outside, target_is_directory=True)
                self.addCleanup(link.unlink)
            with self.assertRaises((ValueError, RunStoreError)):
                pub.commit()
        self.assertFalse(any(outside.iterdir()))
        self.assertFalse(self.store.list_artifacts())

    def test_pub36_old_generation_cannot_publish_even_if_the_worker_label_is_reused(self):
        store = freeze(self.root / 'worker')
        queue(store)
        store.transition_solve_job('J', 'claim', worker='W')
        with Publication(store, 'figures', 'figure_render') as pub:
            path = pub.stage / 'file'
            path.write_bytes(b'recipe')
            pub.add('result/figures/first.recipe.json', 'figure_recipe', path=path)
            with store._connect(write=True) as db:
                db.execute("UPDATE run_kv SET value_json=json_set(value_json,'$.generation',2) WHERE key='solve_job'")
            with self.assertRaisesRegex(RunStoreError, 'owner_changed'):
                pub.commit()
        self.assertFalse(RunStore(store.run_dir).list_artifacts())
        self.assertFalse((store.run_dir / 'result/figures/first.recipe.json').exists())

    def test_pub36_unpublished_member_cannot_issue_even_an_offline_report(self):
        from tests.test_member_publication import MemberPublication
        setup = MemberPublication('test_close18_birth_alone_does_not_publish_a_member')
        self.addCleanup(setup.doCleanups)
        setup.setUp()
        db = Path(setup._receive(setup._spawn('committed'), 18))
        store = RunStore(db.parent.parent)
        with self.assertRaisesRegex(RunStoreError, 'task_identity'):
            build_offline_report(store.run_dir)
        self.assertFalse(store.list_artifacts())
        self.assertFalse((store.run_dir / 'result/report.md').exists())
        self.assertFalse(setup._registry('task_member'))
        self.assertEqual(setup.parent.task_usage()['attempts'], 0)

    def test_pub36_unproven_external_exit_cannot_issue_an_owned_rendering(self):
        from tests.test_execution_closure import ExecutionClosure
        setup = ExecutionClosure('test_close01_unlimited_reconnect')
        self.addCleanup(setup.doCleanups)
        setup.setUp()
        setup.disconnect_failure()
        store = RunStore(setup.store.run_dir)
        with self.assertRaisesRegex(RunStoreError, 'external_exit_unverified'):
            with Publication(store, 'figures', 'figure_render'):
                self.fail('a new rendering would have started')
        self.assertFalse(store.list_artifacts())
        self.assertEqual(setup.endpoint.calls, 1)
        self.assertEqual(store.task_usage()['state'], 'unproven')

    def test_pub35_geometry_preparation_cannot_replace_or_escape_a_registered_version(self):
        from pyfluent_mcp_compat.server import OmpMcpServer
        src = self.root / 's.step'
        src.write_bytes(b'test\xff')
        server = OmpMcpServer(allowed_roots=[self.root], backend_mode='fake')
        server.call_tool('set_workflow_phase', dict(run_dir=str(self.run), layer='mesh'))
        def prepare(name):
            return server.call_tool('geometry_prepare', dict(run_dir=str(self.run), step_path=str(src), output_name=name))
        self.assertEqual(prepare('a.step')['status'], 'ok')
        self.assertEqual(prepare('b.step')['status'], 'ok')
        src.write_bytes(b'new geometry')
        self.assertEqual(prepare('a.step')['status'], 'error')
        self.assertEqual(prepare('../other.step')['status'], 'error')
        self.assertEqual((self.run / 'setup/geometry/a.step').read_bytes(), b'test_')
        self.assertEqual(len(RunStore(self.run).list_artifacts()), 2)

    def test_pub35_hardlink_replacement_does_not_make_shared_bytes_private(self):
        outside = self.root / 'third-party.txt'
        outside.write_bytes(b'not my file')
        linked = self.run / 'result' / 'alias.txt'
        os.link(outside, linked)
        with self.assertRaises((RunStoreError, ValueError)):
            self.store.register_artifact(path=linked, role='review', producer='a')
        self.assertFalse(self.store.list_artifacts())
        self.assertEqual(outside.read_bytes(), b'not my file')

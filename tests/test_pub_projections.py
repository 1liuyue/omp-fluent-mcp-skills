"""SQLite is authoritative even when a projection publisher stalls or dies."""
from __future__ import annotations

from contextlib import contextmanager
import json
import multiprocessing
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.store import RunStore, RunStoreError, audit_run_integrity

_FILES = ('run.json', 'manifest.json', '.evidence/events.jsonl', 'README.md')


def _crash_export(run, last):
    tempfile.tempdir = str(run.parent)
    replace = os.replace

    def crash_after_replace(src, dst):
        replace(src, dst)
        if Path(dst) == run / last:
            os._exit(27)

    with patch.object(os, 'replace', crash_after_replace):
        RunStore(run).register_artifact(path=run / 'result' / last, role='summary', producer='offline')


def _delayed_index(project, ready, resume):
    from omp_platform.project import ProjectError, rebuild_runs_index

    tempfile.tempdir = str(project.parent)
    fsync = os.fsync

    def flush(fd):
        fsync(fd)
        ready.set()
        if not resume.wait(10):
            raise TimeoutError('index publisher was not resumed')

    with patch.object(os, 'fsync', flush):
        try:
            rebuild_runs_index(project)
        except ProjectError as exc:
            if exc.code != 'projection_basis_changed':
                raise


def _delayed_export(run, ready, resume):
    # Pause after reading the facts, before any files are replaced. Use the real
    # serializer and real storage; a writer must be able to commit in this gap.
    tempfile.tempdir = str(run.parent)
    dumps = json.dumps

    def serialize(obj, *args, **kwargs):
        text = dumps(obj, *args, **kwargs)
        if isinstance(obj, dict) and 'events_head_sha256' in obj:
            ready.set()
            if not resume.wait(10):
                raise TimeoutError('publisher was not resumed')
        return text

    with patch.object(json, 'dumps', serialize):
        RunStore(run).export_projections()


class Projections(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(tempfile, 'gettempdir', return_value=temp.name))
        self.run = Path(temp.name) / 'run #1'
        self.store = RunStore(self.run)
        self.store.init_run(decision='audit only')
        self.ctx = multiprocessing.get_context('spawn')

    @contextmanager
    def delayed_export(self, *, project=None):
        ready, resume = self.ctx.Event(), self.ctx.Event()
        target = _delayed_index if project else _delayed_export
        worker = self.ctx.Process(target=target, args=(project or self.run, ready, resume))
        worker.start()
        try:
            self.assertTrue(ready.wait(10), 'publisher did not reach rendering')
            yield
        finally:
            resume.set()
            worker.join(10)
            if worker.is_alive():
                worker.kill()
                worker.join()
            self.assertEqual(worker.exitcode, 0)
            worker.close()

    def test_pub25_commit_without_event_or_clock_change_stays_dirty(self):
        for journal in ('WAL', 'DELETE'):
            with self.subTest(journal=journal):
                with self.store._connect() as db:
                    db.execute(f'PRAGMA journal_mode={journal}')
                with self.delayed_export():
                    with self.store._connect(write=True) as db:
                        db.execute('INSERT OR REPLACE INTO run_kv VALUES (?,?,?)',
                                   ('solver_mode', json.dumps(journal), '2026-01-01T00:00:00Z'))
                        db.execute('UPDATE run_meta SET projection_dirty=1')
                self.assertEqual(self.store.get_run_meta(flush_projections=False)['projection_dirty'], 1)
                self.store.export_projections()
                self.assertEqual(json.loads((self.run / 'run.json').read_bytes())['solver_mode'], journal)

    def test_pub25_audit_does_not_mix_rows_across_a_mid_read_commit(self):
        connect = sqlite3.connect
        with self.store._connect() as writer:
            def trace(sql):
                if 'FROM events' in sql and not writer.total_changes:
                    writer.execute('BEGIN IMMEDIATE')
                    writer.execute("INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                                   "VALUES ('2026-01-01','frame','later','record',0,'ok','{}')")
                    writer.execute("UPDATE run_meta SET projection_dirty=1")
                    writer.commit()

            def observe(*args, **kwargs):
                db = connect(*args, **kwargs)
                db.set_trace_callback(trace)
                return db

            with patch.object(sqlite3, 'connect', observe):
                audit = audit_run_integrity(self.run)
        self.assertEqual([issue['reason'] for issue in audit['issues']], ['basis_changed'])
        self.assertEqual(audit['event_chain']['count'], 1)
        self.assertTrue(self.store.get_run_meta(flush_projections=False)['projection_dirty'])

    def test_pub26_late_old_publisher_cannot_overwrite_new_artifact(self):
        with self.delayed_export():
            path = self.run / 'result' / 'data'
            path.write_bytes(b'confirmed')
            artifact = self.store.register_artifact(path=path, role='summary', producer='offline')
            current = {rel: (self.run / rel).read_bytes() for rel in _FILES}
        self.assertEqual({rel: (self.run / rel).read_bytes() for rel in _FILES}, current)
        self.assertEqual(json.loads(current['manifest.json'])['artifacts'][0]['sha256'], artifact['sha256'])
        self.assertIn(b'result/data', current['.evidence/events.jsonl'])

    def test_pub26_older_project_index_cannot_hide_new_run_or_changed_row(self):
        from omp_platform.project import init_project, init_project_run, rebuild_runs_index

        project = Path(init_project(self.run.parent, 'index-test')['project_dir'])
        first = RunStore(init_project_run(project, run_id='first', decision='base')['run_dir'])
        index = project / 'runs' / 'INDEX.md'
        with self.delayed_export(project=project):
            init_project_run(project, run_id='second', decision='next')
        self.assertIn(b'`second`', index.read_bytes())
        with self.delayed_export(project=project):
            with first._connect(write=True) as db:
                db.execute("UPDATE run_meta SET decision='changed', projection_dirty=1")
            rebuild_runs_index(project)
        self.assertIn(b'changed', index.read_bytes())

    def test_pub27_crash_after_first_or_last_rename_requires_rebuild_not_reexecution(self):
        for last in ('run.json', 'README.md'):
            with self.subTest(last=last):
                path = self.run / 'result' / last
                path.write_bytes(b'committed')
                old_manifest = (self.run / 'manifest.json').read_bytes()
                old_head = json.loads((self.run / 'run.json').read_bytes())['events_head_sha256']
                worker = self.ctx.Process(target=_crash_export, args=(self.run, last))
                worker.start()
                worker.join(10)
                if worker.is_alive():
                    worker.kill()
                    worker.join()
                self.assertEqual(worker.exitcode, 27)
                worker.close()
                new_head = json.loads((self.run / 'run.json').read_bytes())['events_head_sha256']
                self.assertNotEqual(new_head, old_head)
                self.assertEqual((self.run / 'manifest.json').read_bytes() == old_manifest, last == 'run.json')
                audit = audit_run_integrity(self.run)
                self.assertFalse(audit['ok'])
                self.assertTrue(audit['projections']['dirty'])
                if last == 'run.json':
                    self.assertIn('manifest.json', {i.get('rel_path') for i in audit['issues']})
                self.store.export_projections()
                self.assertEqual(json.loads((self.run / 'run.json').read_bytes())['events_head_sha256'], new_head)
                self.assertIn(f'result/{last}'.encode(), (self.run / 'manifest.json').read_bytes())
                self.assertTrue(audit_run_integrity(self.run)['ok'])

    def test_pub28_consistent_older_chain_and_head_do_not_override_ledger(self):
        old = {rel: (self.run / rel).read_bytes() for rel in _FILES}
        self.store.append_event(phase='frame', action='review', target='validation', mutating=False, status='ok')
        for rel, data in old.items():
            (self.run / rel).write_bytes(data)
        audit = audit_run_integrity(self.run)
        self.assertFalse(audit['ok'])
        self.assertFalse(audit['event_chain']['ok'])
        self.assertIn('run.json', {i.get('rel_path') for i in audit['issues']})
        self.assertEqual((self.run / 'run.json').read_bytes(), old['run.json'])
        self.store.export_projections()
        self.assertEqual(audit_run_integrity(self.run)['event_chain']['count'], 2)

    def test_pub28_replace_failure_keeps_single_commit_and_allows_rebuild(self):
        # A directory at the destination forces a real replace failure.
        target = self.run / 'manifest.json'
        target.unlink()
        target.mkdir()
        data = self.run / 'result' / 'values'
        data.write_bytes(b'values')
        self.store.register_artifact(path=data, role='summary', producer='offline')
        self.assertTrue(self.store.get_run_meta(flush_projections=False)['projection_dirty'])
        self.assertEqual([a['rel_path'] for a in self.store.list_artifacts()], ['result/values'])
        with self.assertRaises(OSError):
            self.store.export_projections()
        target.rmdir()
        self.store.export_projections()
        audit = audit_run_integrity(self.run)
        self.assertTrue(audit['ok'], audit)
        self.assertEqual(audit['event_chain']['count'], 2)
        self.assertEqual(len(json.loads(target.read_bytes())['artifacts']), 1)

    def test_pub28_missing_and_same_size_replacements_detected_without_dirty(self):
        for rel in _FILES:
            path = self.run / rel
            old = path.read_bytes()
            for missing in (True, False):
                with self.subTest(rel=rel, missing=missing):
                    if missing:
                        path.unlink()
                    else:
                        path.write_bytes(b'!' + old[1:])
                    audit = audit_run_integrity(self.run)
                    self.assertFalse(audit['ok'])
                    self.assertFalse(audit['projections']['dirty'])
                    self.assertIn(rel, {i.get('rel_path') for i in audit['issues']})
                    self.assertEqual(path.exists(), not missing)
                    self.store.export_projections()
                    self.assertEqual(path.read_bytes(), old)

    def test_pub29_readers_do_not_repair_during_render(self):
        from demo.replay_live import replay_run
        from omp_platform.post.assessment import assess_run
        from omp_platform.tx.admission import evaluate_admission
        from tests._assessment_run import freeze

        self.store = freeze(self.run.parent)
        self.run = self.store.run_dir
        project = self.run.parent.parent
        with self.store._connect(write=True) as db:
            db.execute('UPDATE run_meta SET projection_dirty=1')
        path = self.run / 'run.json'
        path.write_bytes(b'{}')
        before = self.store.db_path.read_bytes()
        with self.delayed_export():
            for depth in ('summary', 'full'):
                self.assertEqual(assess_run(self.store, depth=depth)['verification_depth'], depth)
            plan = evaluate_admission(self.store, 'preview', matrix={})
            self.assertEqual(plan['actions'], [])
            pin = dict(path='runs/trial', spec_sha256=self.store.get_run_meta(flush_projections=False)['spec_sha256'])
            self.assertEqual(replay_run(project, pin)['reason'], 'ledger_integrity')
            with self.store.read_snapshot() as view:
                with self.assertRaisesRegex(RunStoreError, 'read_only_snapshot'):
                    view.export_projections()
            self.assertTrue(self.store.get_run_meta()['projection_dirty'])
            self.assertEqual(path.read_bytes(), b'{}')
            self.assertEqual(self.store.db_path.read_bytes(), before)
        self.assertTrue(audit_run_integrity(self.run)['ok'])

    def test_pub29_index_audit_and_rebuild_never_repair_sibling_projections(self):
        from omp_platform.project import init_project, init_project_run

        project = init_project(self.run.parent, 'projection-test')['project_dir']
        first = RunStore(init_project_run(project, run_id='base', decision='A|B')['run_dir'])
        other = RunStore(init_project_run(project, run_id='next', decision='other')['run_dir'])
        index = first.run_dir.parent / 'INDEX.md'
        saved = index.read_bytes()
        self.assertIn(br'A\|B', saved)
        index.write_bytes(saved.replace(b'next', b'lost'))
        with other._connect(write=True) as db:
            db.execute('UPDATE run_meta SET projection_dirty=1')
        sibling = other.run_dir / 'run.json'
        sibling.unlink()
        audit = audit_run_integrity(first.run_dir)
        self.assertFalse(audit['ok'])
        self.assertIn('runs/INDEX.md', {i.get('rel_path') for i in audit['issues']})
        self.assertIn(b'lost', index.read_bytes())
        first.export_projections()
        self.assertEqual(index.read_bytes(), saved)
        self.assertTrue(other.get_run_meta(flush_projections=False)['projection_dirty'])
        self.assertFalse(sibling.exists())

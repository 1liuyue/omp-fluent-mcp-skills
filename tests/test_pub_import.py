"""External publication through ingest-run: byte integrity is not controlled provenance."""
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from omp_platform.post.solve_evidence import verified_solution
from omp_platform.project.artifact_view import ArtifactView
from omp_platform.store import RunStore, RunStoreError, ingest_external_run


def _run_cli(*args):
    from contextlib import redirect_stdout, redirect_stderr
    from io import StringIO
    from omp_fluent_mcp.cli import main
    with redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()) as errors:
        code = main([str(arg) for arg in args])
    return code, json.loads(output.getvalue() or errors.getvalue())


def _abort(root, run, boundary):
    from omp_platform.store import _publish_files as disk
    tempfile.tempdir = str(root)
    case, data = root / 'source.cas.h5', root / 'source.dat.h5'
    if boundary in ('partial-copy', 'before-hash'):
        original = shutil.copyfileobj

        def transfer(src, dst):
            if boundary == 'partial-copy':
                dst.write(src.read(1))
            else:
                original(src, dst)
            dst.flush()
            os._exit(41)
        shutil.copyfileobj = transfer
    elif boundary == 'first-replace':
        original = os.replace

        def rename(old, new):
            original(old, new)
            if Path(new).name == 'final.cas.h5':
                os._exit(42)
        os.replace = rename
    elif boundary == 'installed':
        original = disk.install

        def install(store, changes):
            original(store, changes)
            os._exit(43)
        disk.install = install
    elif boundary == 'committed':
        RunStore._project_committed = lambda self: os._exit(44)
    ingest_external_run(run, cas_path=case, dat_path=data)


def _race(root, run, src, barrier, pipe):
    tempfile.tempdir = str(root)
    from omp_platform.store._publication import Publication
    original = Publication.commit

    def simultaneous(pub, **kw):
        barrier.wait(timeout=60)
        return original(pub, **kw)
    try:
        with patch.object(Publication, 'commit', simultaneous):
            result = ingest_external_run(run, cas_path=src)
            pipe.send(result['status'])
    except RunStoreError as exc:
        pipe.send(str(exc))
    finally:
        pipe.close()


class ImportPublication(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name).resolve()
        self.case, self.data = root / 'source.cas.h5', root / 'source.dat.h5'
        self.case.write_bytes(b'case')
        self.data.write_bytes(b'data')
        self.run = root / 'external'
        self.store = RunStore(self.run)

    def ingest(self, **kwargs):
        return ingest_external_run(self.run, cas_path=self.case, dat_path=self.data, **kwargs)

    def test_pub05_registration_abort_does_not_leave_case_without_data(self):
        self.store.init_run(decision='external')
        with self.store._connect(write=True) as conn:
            conn.execute("""CREATE TRIGGER fail_second BEFORE INSERT ON artifacts WHEN NEW.role='final_data'
                            BEGIN SELECT RAISE(ABORT, 'injected registration failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, 'injected registration failure'):
            self.ingest()
        reopened = RunStore(self.run)
        self.assertEqual(reopened.list_artifacts(), [])
        self.assertFalse(any((self.run / 'solve/final').iterdir()))
        with reopened._connect(write=True) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM events WHERE action='ingest_external_run'").fetchone()[0], 0)
            conn.execute('DROP TRIGGER fail_second')
        self.assertTrue(self.ingest()['ok'])
        with self.assertRaisesRegex(ValueError, 'no_committed_solve'):
            verified_solution(reopened, verify_fields=True)

    def test_pub08_replaying_identical_import_is_idempotent(self):
        first = self.ingest()
        with self.store._connect() as conn:
            events = conn.execute('SELECT COUNT(*) FROM events').fetchone()[0]
        second = self.ingest()
        self.assertEqual(second['artifacts'], first['artifacts'])
        (self.run / 'solve/final/final.dat.h5').unlink()
        repaired = self.ingest()
        self.assertEqual((self.run / 'solve/final/final.dat.h5').read_bytes(), b'data')
        self.assertEqual(repaired['artifacts'], first['artifacts'])
        with self.store._connect() as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM events').fetchone()[0], events)
        self.data.write_bytes(b'edit')
        with self.assertRaises(RunStoreError):
            self.ingest()
        self.assertEqual((self.run / 'solve/final/final.dat.h5').read_bytes(), b'data')

    def test_pub34_integrity_and_origin_are_independent(self):
        self.assertEqual(self.ingest()['origin'], 'external')
        summary = ArtifactView(self.run).inspect(verify_hashes=True)
        self.assertEqual(summary['final_integrity']['verdict'], 'EVIDENCE-COMPLETE')
        self.assertEqual(summary['final_integrity']['origin'], 'external')
        self.assertFalse(summary['final_integrity']['controlled'])
        self.assertFalse(summary['assessment']['physical_signoff']['eligible'])

    def _child(self, target, *args):
        proc = multiprocessing.get_context('spawn').Process(target=target, args=(self.root, self.run, *args))
        proc.start()

        def reap():
            if proc.is_alive():
                proc.terminate()
            proc.join(timeout=10)
            self.assertFalse(proc.is_alive())
            proc.close()
        self.addCleanup(reap)
        return proc

    def _crash(self, boundary, code):
        self.store.init_run(decision='external')
        proc = self._child(_abort, boundary)
        proc.join(timeout=25)
        self.assertEqual(proc.exitcode, code)
        return RunStore(self.run)

    def test_pub01_partial_copy_is_private_and_never_adopted(self):
        store = self._crash('partial-copy', 41)
        self.assertEqual(store.list_artifacts(), [])
        self.assertFalse(any((self.run / 'solve/final').iterdir()))
        self.assertTrue(self.ingest()['ok'])
        self.assertEqual((self.run / 'solve/final/final.cas.h5').read_bytes(), self.case.read_bytes())

    def test_pub02_copy_before_hash_is_not_a_published_case(self):
        self._crash('before-hash', 41)
        self.assertEqual(ArtifactView(self.run).verify_final_integrity()['checked_count'], 0)
        self.assertFalse(any((self.run / 'solve/final').iterdir()))
        self.assertTrue(self.ingest()['ok'])

    def test_pub04_first_file_installed_requires_recovery_before_retry(self):
        store = self._crash('first-replace', 42)
        final = self.run / 'solve/final'
        self.assertTrue((final / 'final.cas.h5').exists())
        self.assertFalse((final / 'final.dat.h5').exists())
        self.assertEqual(store.list_artifacts(), [])
        self.assertFalse(ArtifactView(self.run).verify_final_integrity()['controlled'])
        self.assertTrue((final / 'final.cas.h5').exists())  # reader did not adopt or compensate
        self.assertTrue(self.ingest()['ok'])
        self.assertIsNone(store.get_kv('artifact_pending'))
        self.assertEqual({a['role'] for a in store.list_artifacts()}, {'final_case', 'final_data'})

    def test_pub06_installed_but_uncommitted_cannot_be_promoted_by_repair(self):
        store = self._crash('installed', 43)
        final = self.run / 'solve/final'
        self.assertEqual(len(list(final.iterdir())), 2)
        self.assertFalse(store.list_artifacts())
        audit = _run_cli('audit-run', self.run)
        self.assertNotEqual(audit[0], 0)
        self.assertIn('publication_pending', str(audit[1]))
        self.assertEqual(ArtifactView(self.run).verify_final_integrity()['verdict'], 'UNKNOWN')
        self.assertEqual(_run_cli('recover-publication', self.run)[1]['restored'], True)
        self.assertFalse(any(final.iterdir()))
        self.assertFalse(_run_cli('recover-publication', self.run)[1]['restored'])
        self.assertFalse(store.list_artifacts())
        self.assertTrue(self.ingest()['ok'])

    def test_pub06_repair_will_not_remove_an_unidentified_replacement(self):
        store = self._crash('installed', 43)
        target = self.run / 'solve/final/final.dat.h5'
        target.write_bytes(b'other')
        code, out = _run_cli('recover-publication', self.run)
        self.assertNotEqual(code, 0)
        self.assertIn('publication_recovery_conflict', str(out))
        self.assertEqual(target.read_bytes(), b'other')
        self.assertFalse(store.list_artifacts())
        self.assertIsNotNone(store.get_kv('artifact_pending'))

    def test_pub07_committed_import_before_projection_only_needs_export(self):
        store = self._crash('committed', 44)
        self.assertTrue(store.get_run_meta()['projection_dirty'])
        self.assertFalse(store.get_kv('artifact_pending'))
        self.assertEqual(ArtifactView(self.run).verify_final_integrity()['origin'], 'external')
        self.assertFalse(_run_cli('recover-publication', self.run)[1]['restored'])
        self.assertEqual(_run_cli('rebuild-projections', self.run)[0], 0)
        self.assertFalse(store.get_run_meta()['projection_dirty'])
        self.assertEqual(len(store.list_artifacts()), 2)
        with store._connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM events WHERE action='ingest_external_run'").fetchone()[0], 1)

    def _compete(self, same):
        ctx = multiprocessing.get_context('spawn')
        barrier = ctx.Barrier(2)
        second = self.root / 'alternative.cas.h5'
        second.write_bytes(self.case.read_bytes() if same else b'different case')
        handles = []
        for src in (self.case, second):
            recv, send = ctx.Pipe(duplex=False)
            self.addCleanup(recv.close)
            child = self._child(_race, src, barrier, send)
            send.close()
            handles.append((child, recv))
        results = []
        for proc, channel in handles:
            self.assertTrue(channel.poll(75))
            results.append(channel.recv())
            proc.join(10)
            self.assertEqual(proc.exitcode, 0)
        self.assertEqual(results.count('ok'), 2 if same else 1, results)
        winner = (self.case, second)[results.index('ok')]
        self.assertEqual((self.run / 'solve/final/final.cas.h5').read_bytes(), winner.read_bytes())
        self.assertEqual(ArtifactView(self.run).verify_final_integrity()['origin'], 'external')
        with self.store._connect() as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM events WHERE action='ingest_external_run'").fetchone()[0], 1)
            self.assertEqual(conn.execute('SELECT count(*) FROM artifacts').fetchone()[0], 1)

    def test_pub09_equal_bytes_publish_once_for_two_processes(self):
        self._compete(True)

    def test_pub09_two_processes_cannot_replace_the_winner(self):
        self._compete(False)

    def test_pub19_cli_variants_and_role_or_producer_collisions(self):
        transcript = self.root / 'source.trn'
        transcript.write_text('Fluent transcript\n')
        for index, options in enumerate(([], ['--dat', self.data], ['--dat', self.data, '--trn', transcript]), 1):
            run = self.root / ('target' + str(index))
            code, out = _run_cli('ingest-run', run, '--cas', self.case, *options)
            self.assertEqual(code, 0, out)
            self.assertEqual(len(out['artifacts']), index)
            self.assertEqual(out['origin'], 'external')
            self.assertFalse(RunStore(run).list_transactions())
        for label in (' cFd_Transaction ', 'render_worker', 'figure_render', 'study', 'omp_platform.post.report'):
            with self.subTest(label=label), self.assertRaisesRegex(RunStoreError, 'reserved_producer'):
                self.ingest(producer=label)
        with self.assertRaisesRegex(RunStoreError, 'role_mismatch'):
            ingest_external_run(self.run, cas_path=self.data, dat_path=self.case)
        final = self.run / 'solve/final/final.cas.h5'
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b'private')
        with self.assertRaises(RunStoreError):
            self.ingest()
        self.assertEqual(final.read_bytes(), b'private')
        self.assertFalse(self.store.list_artifacts())

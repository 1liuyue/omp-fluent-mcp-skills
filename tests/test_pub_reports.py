"""Report publication through the offline command and real RunStore replay."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import multiprocessing
import os
from pathlib import Path
import re
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli import main
from omp_platform.post.facts import read_assessment_facts
from omp_platform.post.report import build_offline_report
from omp_platform.security import atomic_write_text
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import Verdict
from tests._assessment_run import solve
from tests.test_pub_figures import render


def _command(store, *args):
    stream = StringIO()
    with redirect_stdout(stream), redirect_stderr(stream):
        code = main(['build-report', str(store.run_dir), *args])
    return code, json.loads(stream.getvalue())


def _delayed_publisher(root, run, conn):
    tempfile.tempdir = str(root)

    def pause(path, text):
        conn.send('rendered')
        if not conn.poll(20) or conn.recv() != 'publish':
            raise TimeoutError('parent did not release report')
        return atomic_write_text(path, text)

    with conn, patch('omp_platform.post.report.atomic_write_text', pause):
        conn.send(_command(RunStore(run))[0])


def _exit_during_registration(root, run):
    tempfile.tempdir = str(root)
    connect = sqlite3.connect

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)

        def cut(sql):
            if 'INSERT INTO artifacts' in sql and 'result/report.md' in sql:
                os._exit(23)

        db.set_trace_callback(cut)
        return db

    with patch.object(sqlite3, 'connect', traced):
        build_offline_report(run)


class ReportPublication(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(tempfile, 'tempdir', tmp.name))

    def build(self, store):
        code, result = _command(store)
        self.assertEqual(code, 0, result)
        self.assertTrue(result['command_outcome']['met'])
        return Path(result['report_path']), result['assessment']

    def test_pub31_exit_during_registration_does_not_leave_a_false_delivery(self):
        store = solve(self.root)
        path, _ = self.build(store)
        rows = store.list_artifacts()
        old = path.read_bytes()
        store.set_gate(gate_id='delivery', verdict=Verdict.EVIDENCE_COMPLETE, reason='interrupted revision')
        ctx = multiprocessing.get_context('spawn')
        proc = ctx.Process(target=_exit_during_registration, args=(self.root, store.run_dir))
        proc.start()
        try:
            proc.join(20)
            self.assertEqual(proc.exitcode, 23)
        finally:
            if proc.is_alive():
                proc.terminate()
                proc.join(5)
            proc.close()
        reopened = RunStore(store.run_dir)
        self.assertEqual(reopened.list_artifacts(), rows)
        observed = path.read_bytes() if path.exists() else None
        code, checked = _command(reopened, '--check')
        if observed != old:
            self.assertNotEqual(code, 0)
            self.assertNotEqual(checked['assessment']['delivery']['state'], 'complete')
        self.assertEqual(path.read_bytes() if path.exists() else None, observed)
        path, retry = self.build(reopened)
        self.assertIn(b'interrupted revision', path.read_bytes())
        self.assertEqual(retry['delivery']['state'], 'complete')
        self.assertEqual(len(reopened.list_transactions()), 1)

    def test_pub31_manual_notes_are_not_overwritten_or_authenticated(self):
        store = solve(self.root)
        path, original = self.build(store)
        before = store.list_artifacts()
        edited = path.read_bytes() + '\n## 人工补充\n待复核压降区间。\n'.encode()
        path.write_bytes(edited)
        code, failed = _command(store)
        self.assertNotEqual(code, 0)
        self.assertIn('report', failed['message'])
        self.assertEqual(path.read_bytes(), edited)
        self.assertEqual(RunStore(store.run_dir).list_artifacts(), before)
        code, checked = _command(store, '--check')
        self.assertNotEqual(code, 0)
        self.assertEqual(checked['assessment']['delivery']['state'], 'stale')
        self.assertEqual(checked['assessment']['numerical'], original['numerical'])
        saved = path.rename(path.with_name('manual.md'))
        _, rebuilt = self.build(store)
        self.assertEqual(rebuilt['delivery']['state'], 'complete')
        self.assertEqual(saved.read_bytes(), edited)

    def test_pub31_sql_abort_preserves_issued_report_and_allows_delivery_only_retry(self):
        store = solve(self.root)
        path, original = self.build(store)
        old = path.read_bytes()
        rows = store.list_artifacts()
        job, txs = store.get_kv('solve_job'), store.list_transactions()
        store.set_gate(gate_id='delivery', verdict=Verdict.EVIDENCE_COMPLETE, reason='verified revision')
        with store._connect(write=True) as db:
            db.execute("""CREATE TRIGGER fail_report BEFORE INSERT ON artifacts WHEN NEW.role='report'
                          BEGIN SELECT RAISE(ABORT, 'report_registration_failure'); END""")
        code, failed = _command(store)
        self.assertNotEqual(code, 0)
        self.assertEqual(failed['status'], 'error')

        reopened = RunStore(store.run_dir)
        self.assertEqual(reopened.list_artifacts(), rows)
        self.assertEqual(path.read_bytes(), old)
        code, checked = _command(reopened, '--check')
        self.assertEqual(code, 0, checked)
        self.assertEqual(checked['assessment']['delivery']['state'], 'complete')
        with reopened._connect(write=True) as db:
            db.execute('DROP TRIGGER fail_report')
        path, retried = self.build(reopened)
        self.assertIn(b'verified revision', path.read_bytes())
        self.assertEqual(retried['delivery']['state'], 'complete')
        self.assertEqual(retried['basis']['numerical'], original['basis']['numerical'])
        self.assertEqual(reopened.list_transactions(), txs)
        self.assertEqual(reopened.get_kv('solve_job'), job)

    def test_pub31_older_process_cannot_replace_newer_diagnostic(self):
        store = solve(self.root)
        path, _ = self.build(store)
        ctx = multiprocessing.get_context('spawn')
        parent, child = ctx.Pipe()
        proc = ctx.Process(target=_delayed_publisher, args=(self.root, store.run_dir, child))
        proc.start()
        child.close()
        try:
            self.assertTrue(parent.poll(20))
            self.assertEqual(parent.recv(), 'rendered')
            store.set_gate(gate_id='delivery', verdict=Verdict.EVIDENCE_COMPLETE, reason='newer issue')
            self.build(store)
            newer = path.read_bytes()
            self.assertIn(b'newer issue', newer)
            parent.send('publish')
            self.assertTrue(parent.poll(20))
            self.assertNotEqual(parent.recv(), 0)
        finally:
            parent.close()
            proc.join(5)
            if proc.is_alive():
                proc.terminate()
                proc.join(5)
            proc.close()
        self.assertEqual(path.read_bytes(), newer)
        self.assertEqual(_command(store, '--check')[0], 0)

    def test_pub31_stopped_publisher_cannot_reissue_completed_job_report(self):
        store = solve(self.root)
        path, _ = self.build(store)
        before = path.read_bytes()
        store.set_gate(gate_id='delivery', verdict=Verdict.EVIDENCE_COMPLETE, reason='late result')

        def stop(path, text):
            result = atomic_write_text(path, text)
            store.revoke_active_grant(stop_scope='task', reason='withdraw delivery')
            return result

        with patch('omp_platform.post.report.atomic_write_text', stop):
            self.assertNotEqual(_command(store)[0], 0)
        self.assertEqual(path.read_bytes(), before)
        self.assertIsNone(store.get_active_grant())
        self.assertEqual(store.get_kv('solve_job')['state'], 'completed')
        self.assertNotEqual(_command(store)[0], 0)

    def test_pub31_unregistered_report_is_preserved_until_user_moves_it(self):
        store = solve(self.root)
        path = store.run_dir / 'result/report.md'
        path.write_bytes(b'field notes')
        self.assertNotEqual(_command(store)[0], 0)
        saved = path.rename(path.with_name('field-notes.md'))
        self.build(store)
        self.assertEqual(saved.read_bytes(), b'field notes')
        self.assertNotIn(b'field notes', path.read_bytes())

    def test_pub32_broken_figure_manifest_allows_honest_diagnostic_not_delivery(self):
        store = solve(self.root, figures=True, converged=False)
        render(store)
        (store.run_dir / 'result/figures/figure_manifest.json').write_bytes(b'{')
        path, assessment = self.build(store)
        self.assertIn(b'iteration_limit', path.read_bytes())
        self.assertNotIn(b'](figures/', path.read_bytes())
        self.assertEqual(assessment['numerical']['state'], 'rejected')
        self.assertNotEqual(assessment['delivery']['state'], 'complete')
        self.assertTrue(assessment['delivery']['report']['synchronized'])
        self.assertEqual(_command(store, '--check')[0], 0)

    def test_pub33_report_snapshot_survives_unrelated_registration(self):
        store = solve(self.root)
        path, original = self.build(store)
        old = path.read_bytes()
        note = store.run_dir / 'solve/unrelated.log'
        note.write_bytes(b'offline observation')
        store.register_artifact(path=note, role='diagnostic', producer='offline')
        code, checked = _command(store, '--check')
        self.assertEqual(code, 0, checked['sync_errors'])
        self.assertEqual(checked['assessment']['delivery']['state'], 'complete')
        self.assertEqual(checked['assessment']['basis'], original['basis'])
        self.assertEqual(path.read_bytes(), old)

    def test_pub34_report_group_index_loss_cannot_downgrade_to_legacy(self):
        store = solve(self.root)
        path, original = self.build(store)
        old = path.read_bytes()
        with store._connect(write=True) as db:
            db.execute("DELETE FROM run_kv WHERE key='artifact_group:report'")
        code, result = _command(store, '--check')
        self.assertNotEqual(code, 0)
        self.assertNotEqual(result['assessment']['delivery']['state'], 'complete')
        self.assertEqual(result['assessment']['numerical'], original['numerical'])
        self.assertEqual(path.read_bytes(), old)
        self.assertIsNone(store.get_kv('artifact_group:report'))

    def test_pub34_v2_report_retains_original_binding_and_is_not_rewritten(self):
        store = solve(self.root)
        note = store.run_dir / 'solve/old.log'
        note.write_bytes(b'legacy registration')
        store.register_artifact(path=note, role='diagnostic', producer='offline')
        with store._connect() as db:
            last = db.execute('SELECT max(seq) FROM events').fetchone()[0]
        path, _ = self.build(store)
        # Recreate a pre-group report in this temporary run. The old issuer included
        # all solve/ registrations, even unrelated diagnostics, in its content marker.
        old_basis = read_assessment_facts(store).basis(legacy=True)['report_content']
        old = re.sub(rb'omp:report:v3:[0-9a-f]+', b'omp:report:v2:' + old_basis.encode(), path.read_bytes())
        path.write_bytes(old)
        with store._connect(write=True) as db:
            db.execute("DELETE FROM events WHERE phase='publication' AND seq>?", (last,))
            db.execute("DELETE FROM run_kv WHERE key='artifact_group:report'")
            digest = sha256_file(path)
            db.execute("UPDATE artifacts SET sha256=?, size_bytes=? WHERE role='report'", (digest, len(old)))
            db.execute("""UPDATE events SET detail_json=json_set(detail_json,'$.sha256',?,'$.size_bytes',?)
                          WHERE action='register_artifact' AND target='result/report.md'""", (digest, len(old)))
        store.export_projections()
        code, checked = _command(store, '--check')
        self.assertEqual(code, 0, checked['sync_errors'])
        self.assertEqual(checked['assessment']['delivery']['state'], 'complete')
        note.write_bytes(b'updated')
        store.register_artifact(path=note, role='diagnostic', producer='offline')
        code, checked = _command(store, '--check')
        self.assertNotEqual(code, 0)
        self.assertIn({'section': 'basis', 'reason': 'report_basis_changed'}, checked['sync_errors'])
        self.assertEqual(path.read_bytes(), old)
        self.assertIsNone(store.get_kv('artifact_group:report'))

    def test_pub32_numerical_or_image_drift_after_generation_prevents_publication(self):
        for figures in (False, True):
            with self.subTest(figures=figures):
                store = solve(self.root / str(figures), figures=figures)
                source = (Path(render(store)['image_path']) if figures
                          else store.run_dir / 'solve/final/final.dat.h5')
                path, original = self.build(store)
                old = path.read_bytes()
                rows = store.list_artifacts()
                store.set_gate(gate_id='delivery', verdict=Verdict.EVIDENCE_COMPLETE, reason='attempted revision')

                def drift(path, text):
                    result = atomic_write_text(path, text)
                    source.write_bytes(source.read_bytes()[::-1])
                    return result

                with patch('omp_platform.post.report.atomic_write_text', drift):
                    code, failure = _command(store)
                self.assertNotEqual(code, 0)
                self.assertIn('basis_changed', failure['message'])
                self.assertEqual(path.read_bytes(), old)
                self.assertEqual(RunStore(store.run_dir).list_artifacts(), rows)
                code, checked = _command(store, '--check')
                self.assertNotEqual(code, 0)
                assessment = checked['assessment']
                self.assertNotEqual(assessment['delivery']['state'], 'complete')
                self.assertEqual(assessment['transaction_integrity']['state'], 'committed')
                if figures:
                    self.assertEqual(assessment['numerical'], original['numerical'])
                else:
                    self.assertEqual(assessment['evidence']['state'], 'invalid')

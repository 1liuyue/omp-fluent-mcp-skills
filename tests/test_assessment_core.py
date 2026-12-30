"""Core assessment requirement derivation, read-only SQLite snapshot isolation, and change detection."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from omp_platform.post.assessment import assess_checks, check, determine_requirements
from omp_platform.post.report import build_offline_report, check_report_sync
from omp_platform.store import RunStore, RunStoreError, sha256_file


class Requirements(unittest.TestCase):
    def test_same_frozen_plan_has_bounded_claims(self):
        spec = dict(mesh_intent={}, execution={'stages': [{'monitor': {}}]}, figures=[dict(macro='pressure')])
        for scope in ('plan', 'read-only', 'check', 'preview', 'dry-run'):
            with self.subTest(scope=scope):
                req = determine_requirements(spec, scope)
                self.assertEqual((req['solve'], req['report'], req['figures']), ('not_applicable', 'not_applicable', []))
        mesh = determine_requirements(spec, 'mesh')
        self.assertEqual((mesh['mesh'], mesh['solve'], mesh['report']), ('required', 'not_applicable', 'not_applicable'))
        for scope in ('solve', 'full', 'deliver'):
            req = determine_requirements(spec, scope)
            self.assertEqual((req['report'], req['figures']), ('required', ['pressure']))
        self.assertEqual(determine_requirements(spec, 'deliver')['execute_solve'], False)
        self.assertEqual(determine_requirements(spec, 'external')['solve'], 'not_applicable')
        self.assertEqual(determine_requirements({}, 'full')['solve'], 'undetermined')
        self.assertEqual(determine_requirements(dict(mesh_intent={}), 'full')['solve'], 'not_applicable')

    def test_regional_setup_never_extends_a_bounded_request(self):
        spec = dict(schema_version=4, mesh_intent={})
        for scope in ('plan', 'preview', 'read-only', 'dry-run', 'check', 'external', 'mesh'):
            with self.subTest(scope=scope):
                req = determine_requirements(spec, scope)
                self.assertEqual(req['mesh'], 'required' if scope == 'mesh' else 'not_applicable')
                for key in ('setup', 'solve', 'report'):
                    self.assertEqual(req[key], 'not_applicable')
                self.assertFalse(req['execute_solve'])
        with self.assertRaises(ValueError):
            determine_requirements(spec, 'regional_setup')
        for scope in ('solve', 'full'):
            req = determine_requirements(spec, scope)
            self.assertEqual((req['mesh'], req['setup'], req['solve']), ('required', 'not_applicable', 'not_applicable'))

    def test_report_without_rendering_is_a_distinct_requirement(self):
        for key in ('monitor', 'transient_monitor'):
            req = determine_requirements(dict(execution={'stages': [{key: {'min_samples': 4}}]}), 'solve')
            self.assertEqual((req['report'], bool(req['figures'])), ('required', False))
        self.assertEqual(determine_requirements(dict(execution={'stages': [{}]}), 'solve')['report'], 'optional')

    def test_verified_failure_is_decisive_but_missing_evidence_is_not(self):
        bad = check('conservation.mass', 'unmet', 'verified', 'mass_exceeded')
        absent = check('steady.window', 'unknown', 'missing', 'no_samples')
        invalid = check('solution.binding', 'unknown', 'invalid', 'hash_mismatch')
        for rows, numerical, evidence in (([bad], 'rejected', 'complete'),
                                          ([absent], 'undetermined', 'incomplete'),
                                          ([invalid], 'undetermined', 'invalid'),
                                          ([bad, absent], 'rejected', 'incomplete'),
                                          ([absent, bad], 'rejected', 'incomplete'),
                                          ([], 'not_applicable', 'not_applicable')):
            n, e = assess_checks(rows)
            self.assertEqual((n['state'], e['state']), (numerical, evidence))
        n, e = assess_checks([check('grid', 'unknown', 'unchecked', 'not_requested', applicability='optional')])
        self.assertEqual((n['state'], bool(e['missing'])), ('not_applicable', False))


class Snapshot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run = Path(temp.name) / 'a #1'
        self.store = RunStore(self.run)
        self.store.init_run(decision='offline review')

    def dirty(self):
        with self.store._connect(write=True) as db:
            db.execute('UPDATE run_meta SET projection_dirty=1')
        (self.run / 'run.json').write_text('{"run_id":"not authoritative"}')

    def test_report_check_does_not_repair_dirty_projections(self):
        build_offline_report(self.run)
        self.dirty()
        check_report_sync(self.run)
        self.assertEqual(self.store.get_run_meta(flush_projections=False)['projection_dirty'], 1)
        self.assertEqual(json.loads((self.run / 'run.json').read_bytes())['run_id'], 'not authoritative')

    def test_missing_db_no_creation_or_bootstrap(self):
        from omp_platform.post.facts import read_assessment_facts
        absent = RunStore(self.run / 'not-initialized')
        with self.assertRaises(RunStoreError):
            read_assessment_facts(absent)
        self.assertFalse(absent.run_dir.exists())

    def test_read_only_connection_and_repeatable_read_while_writer_commits(self):
        self.dirty()
        with self.store.read_snapshot() as view:
            self.assertIsNone(view.get_kv('solve_job'))
            with view._connect() as db:
                with self.assertRaises(sqlite3.OperationalError):
                    db.execute('UPDATE run_meta SET phase="oops"')
            with self.assertRaises(RunStoreError):
                view.set_kv('solve_job', {'state': 'queued'})
            with self.store._connect(write=True) as writer:
                writer.execute("INSERT INTO run_kv VALUES ('solve_job',?,datetime('now'))", (json.dumps({'state': 'queued'}),))
            self.assertIsNone(view.get_kv('solve_job'))
            self.assertEqual(view.get_run_meta()['projection_dirty'], 1)
        self.assertEqual(self.store.get_kv('solve_job')['state'], 'queued')

    def test_read_only_directory_and_pending_unknown_do_not_trigger_recovery(self):
        from omp_platform.post.facts import read_assessment_facts
        tx, _ = self.store.begin_transaction(layer='solve', idempotency_key='a', request={}, preview_sha256='p')
        for state in ('pending', 'unknown-interrupted'):
            if state != 'pending':
                self.store.finalize_transaction(tx_id=tx['tx_id'], status=state)
            self.dirty()
            before = [(path, sha256_file(path)) for path in (self.run / 'run.json', self.store.db_path,
                                                               self.store.evidence_dir / 'events.jsonl')]
            self.store.evidence_dir.chmod(0o555)
            self.store.db_path.chmod(0o444)
            try:
                facts = read_assessment_facts(self.store, depth='full')
                self.assertEqual(facts.has_unresolved_transactions()[0]['status'], state)
                self.assertNotEqual(facts.meta['run_id'], 'not authoritative')
                self.assertFalse(facts.artifacts)
                self.assertFalse(facts.job)
            finally:
                self.store.evidence_dir.chmod(0o755)
                self.store.db_path.chmod(0o644)
            self.assertTrue(all(sha256_file(path) == digest for path, digest in before))

    def test_change_detection_does_not_depend_on_event_sequence(self):
        from omp_platform.post.facts import read_assessment_facts
        path = self.run / 'result/report.md'
        path.write_text('initial')
        self.store.register_artifact(path=path, role='report', producer='omp_platform.post.report')
        facts = read_assessment_facts(self.store, depth='full')
        self.store.append_event(phase='deliver', action='memory_recommend', target='unrelated', mutating=False, status='ok')
        self.assertIsNone(facts.recheck())
        with self.store._connect(write=True) as db:
            db.execute("UPDATE artifacts SET producer='ingest-run'")
        self.assertEqual(facts.recheck(), 'basis_changed')
        facts = read_assessment_facts(self.store, depth='full')
        path.write_text('edited')
        self.assertEqual(facts.recheck(), 'basis_changed')
        self.assertIsNone(facts.job)

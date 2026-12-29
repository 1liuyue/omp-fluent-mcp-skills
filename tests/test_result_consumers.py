"""One real archived solve, multiple independent read and projection paths."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omp_platform.post.assessment import assess_run
from omp_platform.store import RunStore, sha256_file
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._assessment_run import solve
from tests.test_command_outcomes import cli


class Consumers(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])

    def test_summary_case_and_monitor_never_hash_fields_or_flush_projections(self):
        store = solve(self.root)
        with store._connect(write=True) as db:
            db.execute('UPDATE run_meta SET projection_dirty=1')
            seq = db.execute('SELECT MAX(seq) FROM events').fetchone()[0]
        args = dict(run_dir=str(store.run_dir))
        opened = []

        def observe(path):
            opened.append(Path(path).name)
            return sha256_file(path)

        with (patch('omp_platform.project.artifact_view.sha256_file', observe),
              patch('omp_platform.post.solve_evidence.sha256_file', observe)):
            inspected = self.server.call_tool('case_inspect', args)
            summary = self.server.call_tool('run_status', args)
            monitor = self.server.call_tool('solve_monitor', args)
            code, view = cli('inspect-artifacts', store.run_dir)
        self.assertEqual(code, 0)
        self.assertNotIn('final.dat.h5', opened)
        self.assertNotIn('final.cas.h5', opened)
        for result in (inspected, summary, monitor, view):
            self.assertEqual(result['assessment']['verification_depth'], 'summary')
            self.assertEqual(result['assessment']['execution']['state'], 'completed')
            self.assertTrue(result['command_outcome']['met'])
        self.assertNotIn('challenge_nonce', summary['active_grant'])
        self.assertNotIn('gates', monitor['assessment'])
        self.assertEqual(inspected['final_integrity']['verdict'], 'UNKNOWN')
        self.assertEqual(summary['assessment']['evidence']['state'], 'not_checked')
        with store.read_snapshot() as view:
            self.assertTrue(view.get_run_meta()['projection_dirty'])
            with view._connect() as db:
                self.assertEqual(db.execute('SELECT MAX(seq) FROM events').fetchone()[0], seq)

    def test_full_artifact_review_hashes_each_final_field_once_per_snapshot(self):
        store = solve(self.root)
        args = dict(run_dir=str(store.run_dir), verify_hashes=True)
        opened = []

        def observe(path):
            opened.append(Path(path).name)
            return sha256_file(path)

        with (patch('omp_platform.project.artifact_view.sha256_file', observe),
              patch('omp_platform.post.solve_evidence.sha256_file', observe)):
            first = self.server.call_tool('case_inspect', args)
            field = store.run_dir / 'solve/final/final.dat.h5'
            field.write_bytes(field.read_bytes()[::-1])
            second = self.server.call_tool('case_inspect', args)
        self.assertEqual(first['assessment']['numerical']['state'], 'accepted')
        self.assertEqual(second['assessment']['evidence']['state'], 'invalid')
        self.assertEqual(opened.count('final.dat.h5'), 2)

    def test_replacement_during_full_hashing_cannot_publish_the_earlier_verdict(self):
        store = solve(self.root)
        field = store.run_dir / 'solve/final/final.dat.h5'
        initial = field.read_bytes()

        def replace_after_read(path):
            actual = sha256_file(path)
            if Path(path) == field:
                field.write_bytes(initial[::-1])
            return actual

        for api in ('cli', 'mcp'):
            with self.subTest(api=api), patch('omp_platform.project.artifact_view.sha256_file', replace_after_read):
                field.write_bytes(initial)
                if api == 'cli':
                    code, result = cli('inspect-artifacts', store.run_dir, '--verify-hashes')
                else:
                    result = self.server.call_tool('case_inspect', dict(run_dir=str(store.run_dir), verify_hashes=True))
                self.assertEqual(result['assessment']['validity'], 'stale')
                self.assertIn('basis_changed', result['assessment']['reason_codes'])
                self.assertEqual(result['final_integrity']['verdict'], 'BLOCKED')
                self.assertEqual(result['setup_snapshot']['reason'], 'basis_changed')
                self.assertFalse(result['command_outcome']['met'])
                self.assertIn('basis_changed', result['command_outcome']['reason_codes'])
                self.assertFalse(any(item['hash_verified'] for item in result['artifacts']))
                if api == 'cli':
                    self.assertNotEqual(code, 0)
        self.assertEqual(store.get_kv('solve_job')['state'], 'completed')

    def test_crash_before_completion_cannot_claim_or_rerun_and_returns_reason(self):
        store = solve(self.root, completed=False)
        with patch('omp_fluent_mcp.worker.process_job', side_effect=AssertionError('unexpected claim')):
            code, view = cli('solve', 'run', store.run_dir)
        self.assertNotEqual(code, 0)
        self.assertFalse(view['command_outcome']['met'])
        self.assertEqual(view['reason'], 'job_reconciliation_required')
        self.assertEqual(view['state'], 'running')
        self.assertEqual(view['assessment']['execution']['state'], 'indeterminate')
        self.assertEqual(view['assessment']['transaction_integrity']['state'], 'committed')
        self.assertEqual(store.get_kv('solve_job')['state'], 'running')

    def test_completion_cannot_borrow_another_terminal_receipt_or_certify_current_job(self):
        from tests.test_signoff_assessment import PROFILE
        store = solve(self.root, profile=PROFILE)
        args = dict(run_dir=str(store.run_dir), verify_hashes=True)
        with store._connect(write=True) as db:
            db.execute("UPDATE run_kv SET value_json=json_set(value_json, '$.detail', 'tx-unrelated') WHERE key='solve_job'")
        code, issued = cli('build-report', store.run_dir)
        self.assertEqual(code, 0)
        review = self.server.call_tool('case_inspect', args)['assessment']
        self.assertEqual(review['execution']['job_state'], 'completed')
        self.assertEqual(review['execution']['state'], 'indeterminate')
        self.assertEqual(review['transaction_integrity']['state'], 'indeterminate')
        self.assertEqual(review['numerical']['state'], 'blocked')
        self.assertFalse(review['physical_signoff']['eligible'])
        self.assertNotEqual(cli('solve', 'run', store.run_dir)[0], 0)
        with patch('omp_platform.project.cleanup.cleanup_run', side_effect=AssertionError('unsafe prune')) as cleanup:
            self.assertNotEqual(cli('solve', 'run', store.run_dir, '--prune-obsolete-segments')[0], 0)
            cleanup.assert_not_called()
        text = Path(issued['report_path']).read_text(encoding='utf8')
        self.assertIn('job_transaction_mismatch', text)
        self.assertIn('Numerical: `blocked`', text)
        self.assertEqual(issued['overall_verdict'], 'BLOCKED')

    def test_denied_request_keeps_error_code_and_negative_command_receipt(self):
        store = solve(self.root)
        result = self.server.call_tool('solve_control', dict(run_dir=str(store.run_dir), action='submit'))
        self.assertEqual(result['error_code'], 'layer_blocked')
        self.assertEqual(result['command_outcome']['contract'], 'solve submit')
        self.assertFalse(result['command_outcome']['met'])
        self.assertIn('layer_blocked', result['command_outcome']['reason_codes'])

    def test_full_report_diagnosis_and_reopen_never_resolve_a_completed_job_again(self):
        store = solve(self.root, converged=False)
        run = store.run_dir
        args = dict(run_dir=str(run))
        code, built = cli('build-report', run)
        self.assertEqual(code, 0)
        self.assertIn('rejected', Path(built['report_path']).read_text(encoding='utf-8'))
        diagnostic = Path(built['report_path']).read_text(encoding='utf-8')
        for label in ('Execution: `completed`', 'Transaction integrity: `committed`', 'iteration_limit',
                      'conservation.', 'Numerical: `rejected`', 'numerical evidence: `complete`', 'diagnostic'):
            self.assertIn(label, diagnostic)
        self.assertEqual(self.server.call_tool('set_workflow_phase', dict(args, layer='deliver'))['status'], 'ok')
        rendered = self.server.call_tool('report_build', args)
        code, checked = cli('build-report', run, '--check')
        self.assertEqual(code, 0)
        audit = self.server.call_tool('case_inspect', dict(args, verify_hashes=True))
        with patch('omp_fluent_mcp.worker.process_job', side_effect=AssertionError('unexpected solver replay')):
            code, reopened = cli('solve', 'run', run)
        self.assertEqual(code, 0)
        final = assess_run(RunStore(run), depth='full')
        for receipt in (built, rendered, checked, audit, reopened):
            self.assertTrue(receipt['command_outcome']['met'], receipt)
            review = receipt['assessment']
            self.assertEqual(review['verification_depth'], 'full')
            for key, state in (('execution', 'completed'), ('transaction_integrity', 'committed'),
                               ('numerical', 'rejected'), ('evidence', 'complete'), ('delivery', 'complete'),
                               ('physical_signoff', 'unsigned')):
                self.assertEqual(review[key]['state'], state, review)
                self.assertEqual(review[key]['state'], final[key]['state'])
        self.assertTrue(reopened['reopened'])
        self.assertEqual(len(store.list_transactions()), 1)
        data = run / 'solve/final/final.dat.h5'
        data.write_bytes(data.read_bytes() + b'corrupt')
        audit = self.server.call_tool('case_inspect', dict(args, verify_hashes=True))
        self.assertEqual(audit['final_integrity']['verdict'], 'FAIL')
        self.assertEqual(audit['assessment']['evidence']['state'], 'invalid')
        self.assertNotEqual(cli('build-report', run, '--check')[0], 0)

    def test_s11_crash_after_job_completion_and_before_report_publication(self):
        from tests.test_delivery_assessment import render
        store = solve(self.root, figures=True)
        with patch('omp_fluent_mcp.worker.process_job', side_effect=AssertionError('unexpected solver replay')):
            for stage in ('before_delivery', 'published_figures'):
                if stage == 'published_figures':
                    render(store)
                code, receipt = cli('solve', 'run', store.run_dir)
                self.assertEqual(code, 2)
                self.assertFalse(receipt['command_outcome']['met'])
                self.assertEqual(receipt['state'], 'completed')
                self.assertEqual(receipt['assessment']['numerical']['state'], 'accepted')
                self.assertNotEqual(receipt['assessment']['delivery']['state'], 'complete')
            self.assertEqual(cli('build-report', store.run_dir)[0], 0)
            self.assertEqual(cli('solve', 'run', store.run_dir)[0], 0)
        self.assertEqual(len(store.list_transactions()), 1)

    def test_ingest_success_is_not_controlled_execution(self):
        case = self.root / 'outside.cas.h5'
        case.write_bytes(b'external case')
        code, result = cli('ingest-run', self.root / 'imported', '--cas', case)
        self.assertEqual(code, 0)
        self.assertTrue(result['command_outcome']['met'])
        self.assertEqual(result['assessment']['scope'], 'external')
        self.assertEqual(result['assessment']['evidence']['missing'], ['controlled_history'])
        self.assertEqual(result['assessment']['execution']['state'], 'not_started')

    def test_technical_operation_has_no_claim_about_independent_validation(self):
        from omp_platform.post.outcomes import evaluate_command
        data = dict(status='ok', results=[dict(readback_verified=True, operations=['load_mesh'], case_verdict='UNKNOWN')])
        self.assertTrue(evaluate_command('profile qualify', None, data)['met'])
        data['results'][0]['readback_verified'] = False
        self.assertFalse(evaluate_command('profile qualify', None, data)['met'])
        for contract, fields in (
            ('solve submit', dict(job={'state': 'blocked'})), ('reopen-check', dict(reloaded=False)),
            ('mesh-check', dict(overall_verdict='FAIL')), ('research-report --verify', dict(verdict='FAIL', files=['x'])),
            ('build-report --check', dict(status='stale')),
            ('regional-study evaluate', dict(all_qualified=True, gci=dict(meets_limit=False))),
        ):
            with self.subTest(command=contract):
                self.assertFalse(evaluate_command(contract, None, {'status': 'ok', **fields})['met'])

    def test_wire_projection_no_credentials_and_no_nonfinite_numbers(self):
        from omp_platform.post.outcomes import wire_result
        raw = dict(data=[float('inf'), 1.5, float('nan')], details={'password': 'never', 'approval_token': 'secret'})
        out = wire_result(raw)
        serialized = json.dumps(out, allow_nan=False)
        self.assertNotIn('never', serialized)
        self.assertNotIn('secret', serialized)
        self.assertEqual(out['data'], [None, 1.5, None])
        self.assertIn('non_finite_observation', serialized)
        self.assertEqual(raw['details']['password'], 'never')

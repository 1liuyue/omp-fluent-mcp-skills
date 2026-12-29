"""Real ledgers, file digests, offline batch replay and terminal proofs."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omp_platform.post import assessment
from omp_platform.post.facts import read_assessment_facts
from omp_platform.post.solve_evidence import evidence_check
from omp_platform.store import RunStore
from tests._assessment_run import solve


class RunAssessment(unittest.TestCase):
    def root(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def test_s6_s11_commit_before_job_completion_needs_reconciliation_not_replay(self):
        store = solve(self.root(), completed=False)
        result = assessment.execution_facts(read_assessment_facts(store), 'solve')
        execution, tx = result
        self.assertEqual(execution['state'], 'indeterminate')
        self.assertIn('job_reconciliation_required', execution['reason_codes'])
        self.assertEqual(tx['state'], 'committed')
        self.assertEqual(store.get_kv('solve_job')['state'], 'running')
        self.assertEqual(len(store.list_transactions()), 1)

    def test_direct_commit_is_not_a_fictitious_job(self):
        store = solve(self.root(), job=False)
        execution, tx = assessment.execution_facts(read_assessment_facts(store), 'solve')
        self.assertEqual((execution['state'], tx['state']), ('completed', 'committed'))
        self.assertIsNone(execution['job_id'])
        self.assertIsNone(store.get_kv('solve_job'))

    def test_s5_rollback_and_operator_resolutions_never_substitute_for_one_another(self):
        for resolution, expected, detail in [('mark-aborted', 'operator_resolved', 'operator_aborted'),
                                             ('rollback-verified', 'operator_resolved', 'operator_rollback_attested'),
                                             ('reconciled', 'operator_resolved', 'operator_reconciled'),
                                             (None, 'rollback_verified', 'rollback_verified'),
                                             ('lost', 'unresolved', 'unknown-interrupted')]:
            with self.subTest(resolution=resolution):
                store = RunStore(self.root() / 'run')
                store.init_run(decision='history')
                row, _ = store.begin_transaction(layer='solve', request={'patch': {'solve_spec': True}},
                                                 preview_sha256='P', idempotency_key='a')
                self.assertEqual(assessment.execution_facts(read_assessment_facts(store), 'solve')[1]['state'], 'pending')
                if resolution in ('lost', None):
                    store.finalize_transaction(tx_id=row['tx_id'], status='rolled_back', checkpoint_ref='checkpoint',
                                               error={'rollback': {'verified': resolution is None}})
                else:
                    store.recover_transaction(tx_id=row['tx_id'], resolution=resolution, operator='operator')
                execution, tx = assessment.execution_facts(read_assessment_facts(store), 'solve')
                self.assertEqual(tx['state'], expected)
                self.assertEqual(tx['outcomes'][0]['outcome'], detail)
                self.assertNotEqual(execution['state'], 'completed')

    def test_s1_s2_s7_s14_s15_full_replay_keeps_legacy_stop_reasons(self):
        for options, numerical, evidence, verdict in [({}, 'accepted', 'complete', 'EVIDENCE-COMPLETE'),
                ({'converged': False}, 'rejected', 'complete', 'UNKNOWN'),
                ({'outlet': .96}, 'rejected', 'complete', 'FAIL'),
                ({'outlet': .96, 'missing': True}, 'rejected', 'incomplete', 'FAIL'),
                ({'missing': True}, 'undetermined', 'incomplete', 'UNKNOWN'),
                ({'inconsistent': True}, 'undetermined', 'invalid', 'UNKNOWN')]:
            with self.subTest(options=options):
                store = solve(self.root(), **options)
                legacy = evidence_check(store, store.verify_spec_snapshot_integrity()['spec'])
                self.assertEqual(legacy['verdict'], verdict, legacy)
                if options.get('converged') is False:
                    self.assertEqual(legacy['reason'], 'no_monitored_convergence')
                    self.assertEqual(legacy['stages'][0]['stop'], 'iteration_limit')
                observed = assessment.assess_run(store, scope='solve', depth='full')
                self.assertEqual(observed['execution']['state'], 'completed')
                self.assertEqual(observed['transaction_integrity']['state'], 'committed')
                self.assertEqual(observed['numerical']['state'], numerical, observed)
                self.assertEqual(observed['evidence']['state'], evidence, observed)
                json.dumps(observed, allow_nan=False)

    def test_summary_does_not_open_fields_full_detects_changed_bytes(self):
        store = solve(self.root())
        path = store.run_dir / 'solve/final/final.dat.h5'
        with patch('omp_platform.post.solve_evidence.sha256_file', side_effect=AssertionError('summary rehashed fields')):
            summary = assessment.assess_run(store)
        self.assertEqual(summary['verification_depth'], 'summary')
        self.assertEqual(summary['evidence']['state'], 'not_checked')
        self.assertNotEqual(summary['numerical']['state'], 'accepted')
        path.write_bytes(b'X' * path.stat().st_size)
        full = assessment.assess_run(store, depth='full')
        self.assertEqual(full['evidence']['state'], 'invalid')
        self.assertEqual(full['transaction_integrity']['state'], 'committed')
        self.assertNotEqual(full['numerical']['state'], 'accepted')

    def test_s8_s13_external_import_is_not_platform_execution(self):
        from omp_platform.store import ingest_external_run
        root = self.root()
        case = root / 'external.cas.h5'
        case.write_bytes(b'external case')
        self.assertTrue(ingest_external_run(run_dir=root / 'run', cas_path=case, decision='external')['ok'])
        result = assessment.assess_run(RunStore(root / 'run'), depth='full')
        self.assertEqual(result['scope'], 'external')
        self.assertEqual(result['execution']['state'], 'not_started')
        self.assertEqual(result['transaction_integrity']['state'], 'not_applicable')
        self.assertEqual(result['numerical']['state'], 'not_applicable')
        self.assertIn('controlled_history', result['evidence']['missing'])

    def test_s19_completed_clock_short_window_delivery_and_lost_time_history(self):
        from tests._assessment_run import freeze, solve_in
        from tests.test_command_outcomes import cli
        store = solve_in(freeze(self.root(), transient=True))
        run = store.run_dir
        code, receipt = cli('build-report', run)
        self.assertEqual(code, 0)
        actual = receipt['assessment']
        self.assertEqual(actual['execution']['state'], 'completed')
        self.assertEqual(actual['transaction_integrity']['state'], 'committed')
        self.assertEqual(actual['numerical']['stops'], ['time_steps_completed'])
        self.assertEqual(actual['numerical']['legacy_verdict'], 'UNKNOWN')
        self.assertEqual(actual['numerical']['state'], 'rejected', actual['numerical'])
        self.assertEqual(actual['evidence']['state'], 'complete')
        self.assertEqual(actual['delivery']['state'], 'complete')
        stat = next(row for row in actual['numerical']['checks'] if row['requirement'].endswith('.statistics'))
        self.assertEqual(stat['reason_codes'], ['insufficient_post_burn_in_samples'])
        self.assertEqual((stat['observed'], stat['limit']), (4, 8))
        (run / 'solve/time-history.jsonl').unlink()
        lost = assessment.assess_run(RunStore(run), depth='full')
        self.assertEqual(lost['execution']['state'], 'completed')
        self.assertEqual(lost['numerical']['state'], 'undetermined')
        self.assertEqual(lost['evidence']['state'], 'incomplete')
        self.assertNotEqual(lost['delivery']['state'], 'complete')

    def test_pending_freeze_and_missing_receipt_never_grant_numerical_success(self):
        store = solve(self.root(), job=False)
        (store.run_dir / 'solve/final/reload-receipt.json').unlink()
        observed = assessment.assess_run(store, depth='full')
        self.assertEqual(observed['numerical']['state'], 'undetermined')
        self.assertTrue(observed['evidence']['missing'])
        store.begin_transaction(layer='solve', idempotency_key='pending', request={}, preview_sha256='y')
        result = assessment.assess_run(store, depth='full')
        self.assertEqual(result['numerical']['state'], 'blocked')
        self.assertEqual(result['transaction_integrity']['state'], 'pending')
        self.assertTrue(store.has_unresolved_transactions())

    def test_missing_raw_transcript_is_not_verified_failure(self):
        store = solve(self.root(), converged=False)
        (store.run_dir / 'solve/batch-1.trn').unlink()
        result = assessment.assess_run(store, depth='full')
        self.assertEqual(result['numerical']['state'], 'undetermined')
        self.assertEqual(result['evidence']['state'], 'incomplete')
        self.assertTrue(result['evidence']['missing'])

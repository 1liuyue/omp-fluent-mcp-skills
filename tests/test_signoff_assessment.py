"""Evidence-bound gate decisions stay tied to current frozen bytes and objective eligibility."""
import contextlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from omp_fluent_mcp.cli import main
from omp_platform.post.assessment import assess_run
from omp_platform.post.report import build_offline_report, check_report_sync
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._assessment_run import solve


PROFILE = dict(profile_status='matched_receipts', profile_sha256='c' * 64, build_id='offline-proof',
               pyfluent_version='offline-client', dimension=2, mode='solver')


def historical_pass(store, reviewer='chief-cfd', *, method='autonomous', reason='all physical checks passed', gate='delivery'):
    """Restore legacy ledger rows without signoff basis anchor."""
    record = dict(verdict='PASS', reason=reason, approval_method=method, approver=reviewer)
    with store._connect(write=True) as db:
        db.execute("UPDATE gates SET verdict='PASS',reason=?,approver=?,approval_method=? WHERE gate_id=?",
                   (reason, reviewer, method, gate))
        db.execute("INSERT INTO events(utc,phase,action,target,mutating,status,detail_json) "
                   "VALUES ('2025-01-01T00:00:00Z','decide','set_gate',?,1,'ok',?)", (gate, json.dumps(record)))


class GateAssessment(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(patch.dict(os.environ, OMP_FLUENT_ALLOWED_ROOTS=str(self.root)))
        self.enterContext(patch('omp_fluent_mcp.cli_ops.capability_matrix', return_value=PROFILE))

    def cli(self, store, *extra, actor='reviewer', verdict='PASS', gate='delivery'):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(['gate', 'approve', str(store.run_dir), '--verdict', verdict, '--gate', gate,
                         '--reviewer', actor, '--reason', 'reviewed mechanical evidence', *extra])
        return code, json.loads(out.getvalue() or err.getvalue())

    def test_signoff_binds_to_current_bytes_and_goes_stale_on_mutation(self):
        store = solve(self.root, profile=PROFILE)
        build_offline_report(store.run_dir)
        before = assess_run(store, depth='full')
        self.assertTrue(before['physical_signoff']['eligible'], before)
        self.assertEqual(before['physical_signoff']['state'], 'unsigned')

        code, receipt = self.cli(store)
        self.assertEqual(code, 0, receipt)
        after = assess_run(RunStore(store.run_dir), depth='full')
        self.assertEqual(after['physical_signoff']['state'], 'signed')
        self.assertEqual(after['physical_signoff']['validity'], 'current')
        self.assertEqual(before['numerical'], after['numerical'])
        self.assertEqual(before['evidence'], after['evidence'])
        self.assertEqual(before['basis'], after['basis'])
        self.assertEqual(check_report_sync(store.run_dir)['status'], 'ok')

        # Unrelated session layer updates do not invalidate current signoff.
        store.set_session_layer('unrelated', 'deliver', memory={'stage': 'L5', 'status': 'ok'})
        self.assertEqual(assess_run(store, depth='full')['physical_signoff']['validity'], 'current')

        # Modifying delivered bytes immediately makes signoff stale.
        report = store.run_dir / 'result/report.md'
        report.write_bytes(report.read_bytes() + b'changed')
        stale = assess_run(store, depth='full')
        self.assertEqual(stale['physical_signoff']['validity'], 'stale')
        self.assertFalse(stale['physical_signoff']['eligible'])
        self.assertEqual(stale['numerical'], before['numerical'])

    def test_signed_commit_requires_objective_eligibility(self):
        store = solve(self.root, converged=False, profile=PROFILE)
        build_offline_report(store.run_dir)
        review = assess_run(store, depth='full')
        self.assertEqual(review['delivery']['state'], 'complete')
        self.assertEqual(review['gates']['delivery']['finding'], 'met')
        self.assertEqual(review['gates']['solve_integrity']['finding'], 'unmet')
        self.assertFalse(review['physical_signoff']['eligible'])
        code, err = self.cli(store)
        self.assertNotEqual(code, 0)
        self.assertIn('signoff_ineligible', str(err))
        self.assertFalse(any(g['verdict'] == 'PASS' for g in store.list_gates()))

    def test_mechanical_claims_cannot_bypass_missing_evidence_or_whitespace(self):
        store = solve(self.root)
        self.assertEqual(len(store.list_gates()), 4)
        for gate in ('delivery', 'environment', 'mesh_quality'):
            with self.assertRaises(RunStoreError):
                store.set_gate(gate_id=gate, verdict=Verdict.EVIDENCE_COMPLETE, reason='claimed')
        with self.assertRaises(RunStoreError):
            store.set_gate(gate_id='delivery', verdict=Verdict.PASS, reason='claimed')
        server = OmpMcpServer(backend_mode='fake', allowed_roots=[self.root])
        args = dict(run_dir=str(store.run_dir))
        server.call_tool('set_workflow_phase', dict(args, layer='deliver'))
        bad = server.call_tool('approve_gate', dict(args, gate_id='delivery', verdict=' EVIDENCE-COMPLETE ', reason='bad'))
        self.assertEqual(bad['status'], 'error', bad)
        self.assertEqual(len(store.list_gates()), 4)

    def test_historical_unanchored_decision_is_preserved_as_unverified(self):
        store = RunStore(self.root / 'legacy')
        store.init_run(decision='offline history')
        historical_pass(store, gate='solve_integrity')
        tx, _ = store.begin_transaction(layer='solve', request={}, idempotency_key='new', preview_sha256='x')
        store.finalize_transaction(tx_id=tx['tx_id'], status='committed', readback={})
        row = next(r for r in store.list_gates() if r['gate_id'] == 'solve_integrity')
        self.assertEqual((row['verdict'], row['approver']), ('PASS', 'chief-cfd'))
        review = assess_run(store, depth='full')
        self.assertEqual(review['physical_signoff']['validity'], 'unverified')
        self.assertEqual(review['physical_signoff']['historical_verdict'], 'PASS')

    def test_s9_current_inputs_and_operation_setup_are_not_experimental_validation(self):
        store = solve(self.root, profile=PROFILE)
        full = assess_run(store, depth='full')
        self.assertEqual(full['gates']['environment']['finding'], 'met')
        self.assertEqual(full['gates']['inputs']['finding'], 'met')
        self.assertFalse(full['physical_signoff']['eligible'])
        self.assertNotEqual(full['evidence']['claim'], 'experimental_validation')
        spec = store.verify_spec_snapshot_integrity()['spec']
        source = store.run_dir.parent.parent / spec['source']['rel_path']
        source.write_bytes(source.read_bytes() + b'change')
        self.assertNotEqual(assess_run(store, depth='full')['gates']['inputs']['finding'], 'met')

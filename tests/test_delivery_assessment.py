"""A current publication needs registered, bound bytes, not a Worker flag."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from omp_platform.post.assessment import assess_run
from omp_platform.post.report import build_offline_report, check_report_sync
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx.permissions import required_solve_actions, compute_required_actions
from omp_platform.verdicts import Verdict
from tests._assessment_run import solve, freeze


def render(store):
    from tests.test_pub_figures import render as render_solution
    return render_solution(store)


class Delivery(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_authorization_and_delivery_follow_same_frozen_monitor(self):
        for name in ('monitor', 'transient_monitor'):
            spec = {'schema_version': 4, 'execution': {'stages': [{name: {"window": 2}}]}}
            self.assertEqual(required_solve_actions(spec, delivery=True), compute_required_actions(spec, include_report=True))
            self.assertIn('deliver', required_solve_actions(spec, delivery=True))
            self.assertNotIn('deliver', required_solve_actions(spec))

    def reopen(self, store):
        return assess_run(RunStore(store.run_dir), depth='full', scope='solve')

    def test_s10_s11_no_figures_report_gate_and_memory_are_not_a_dependency_cycle(self):
        store = solve(self.root, converged=False)
        self.assertEqual(self.reopen(store)['delivery']['state'], 'pending')
        result = build_offline_report(store.run_dir)
        self.assertEqual(self.reopen(store)['delivery']['state'], 'complete')
        store.set_gate(gate_id='delivery', verdict=Verdict.EVIDENCE_COMPLETE, reason='diagnostic file verified')
        store.set_session_layer('reader', 'deliver', memory={'stage': 'L5', 'status': 'ok',
                                                            'recommended_ids': ['user/unrelated']})
        sync = check_report_sync(store.run_dir)
        self.assertEqual(sync['status'], 'ok', sync)
        observed = self.reopen(store)
        self.assertEqual(observed['delivery']['state'], 'complete')
        self.assertEqual(observed['numerical']['state'], 'rejected')
        path = Path(result['report_path'])
        path.write_bytes(path.read_bytes() + b'changed')
        changed = self.reopen(store)
        self.assertEqual(changed['delivery']['state'], 'stale')
        self.assertEqual(changed['numerical'], observed['numerical'])
        self.assertEqual(changed['basis']['numerical'], observed['basis']['numerical'])
        self.assertEqual(check_report_sync(store.run_dir)['status'], 'stale')
        path.unlink()
        self.assertFalse(self.reopen(store)['delivery']['report']['exists'])

    def test_s3_s12_rendering_and_current_bytes_do_not_change_numerics(self):
        from tests.test_pub_figures import planar_run
        store = planar_run(self.root)
        build_offline_report(store.run_dir)
        initial = self.reopen(store)
        self.assertEqual(initial['numerical']['state'], 'accepted')
        self.assertEqual(initial['delivery']['state'], 'partial')
        rendered = render(store)
        self.assertTrue(rendered['image_rendered'], rendered)
        self.assertNotEqual(self.reopen(store)['delivery']['state'], 'complete')
        build_offline_report(store.run_dir)
        verified = self.reopen(store)
        self.assertEqual(verified['delivery']['state'], 'complete', verified['delivery'])
        image = Path(rendered['image_path'])
        content = image.read_bytes()
        image.write_bytes(content[::-1])
        self.assertEqual(self.reopen(store)['delivery']['state'], 'stale')
        image.unlink()
        removed = self.reopen(store)
        self.assertNotEqual(removed['delivery']['state'], 'complete')
        self.assertEqual(removed['numerical'], initial['numerical'])
        image.write_bytes(content)
        final = store.run_dir / 'solve/final/final.dat.h5'
        final.write_bytes(final.read_bytes() + b'drift')
        invalid = self.reopen(store)
        self.assertEqual(invalid['evidence']['state'], 'invalid')
        self.assertNotEqual(invalid['delivery']['state'], 'complete')
        self.assertEqual(invalid['transaction_integrity']['state'], 'committed')

    def test_diagnostic_report_with_required_plots_and_no_joint_stop(self):
        store = solve(self.root, figures=True, converged=False)
        result = build_offline_report(store.run_dir)
        self.assertIn('iteration_limit', Path(result['report_path']).read_text(encoding='utf-8'))
        reviewed = self.reopen(store)
        self.assertEqual(reviewed['execution']['state'], 'completed')
        self.assertEqual(reviewed['transaction_integrity']['state'], 'committed')
        self.assertEqual(reviewed['numerical']['state'], 'rejected')
        self.assertEqual(reviewed['evidence']['state'], 'complete')
        self.assertEqual(reviewed['delivery']['state'], 'partial')
        self.assertTrue(reviewed['delivery']['report']['synchronized'])

    def test_reopen_rejects_unregistered_or_foreign_report_even_with_the_same_content(self):
        store = solve(self.root)
        path = Path(build_offline_report(store.run_dir)['report_path'])
        with self.assertRaisesRegex(RunStoreError, 'protected_artifact_identity'):
            store.register_artifact(path=path, role='report', producer='other')
        with store._connect(write=True) as db:
            db.execute("UPDATE artifacts SET producer='other' WHERE role='report'")
        self.assertEqual(self.reopen(store)['delivery']['state'], 'stale')
        with store._connect(write=True) as db:
            db.execute("DELETE FROM artifacts WHERE role='report'")
        self.assertNotEqual(self.reopen(store)['delivery']['state'], 'complete')

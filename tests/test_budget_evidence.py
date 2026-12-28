"""Retain the exact RSS boundary reading without publishing a fictitious solver batch."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from omp_platform.jobs.supervision import MemoryBudgetExceeded, check_budget
from omp_platform.store import RunStore
from omp_platform.tx import SagaExecutor, compile_transaction_plan
from omp_platform.tx.simulation_spec import normalize_project
from tests.test_convergence_policy import planar_isothermal


class BudgetEvidence(TestCase):
    @staticmethod
    def sample(count):
        tree, extra = 2_000_000_000, count * 500_000_000
        return dict(tree_processes=3, tree_rss_bytes=tree, detached_processes=count,
                    detached_rss_bytes=extra, rss_bytes=tree+extra)

    def test_exact_limit_is_allowed_next_sample_is_preserved_without_resampling(self):
        with TemporaryDirectory() as root, patch("omp_platform.jobs.supervision.worker_memory",
                                               side_effect=[self.sample(4), self.sample(5)]) as measure:
            limits = {"max_ram_gb": 4}
            self.assertEqual(check_budget(root, limits, 1)[0], 4_000_000_000)
            with self.assertRaises(MemoryBudgetExceeded) as caught:
                check_budget(root, limits, 2)
            self.assertEqual(caught.exception.memory_budget,
                             dict(limit_bytes=4_000_000_000, samples=[dict(self.sample(5), elapsed_s=2)]))
            self.assertEqual(measure.call_count, 2)

    def test_trigger_and_preceding_readings_survive_rollback_or_freeze(self):
        for segmented in (True, False):
            for verified in (True, False):
                with self.subTest(segmented=segmented, verified=verified), TemporaryDirectory() as root:
                    self.replay(Path(root), segmented, verified)

    def replay(self, root, segmented, verified):
        store = RunStore(root)
        store.init_run(decision="budget evidence")
        proposal = store.propose_grant(scope="write-approved", allow_actions=["solve"])
        grant = store.approve_grant_oob(nonce=proposal["challenge_nonce"], grantor="test")
        spec, _ = normalize_project(planar_isothermal())
        spec["resource_limits"].update(max_ram_gb=4, min_free_disk_gb=.001)
        plan = compile_transaction_plan(spec, {"solve_spec": True}, registered_source="mesh")
        backend = Mock(backend_name="unit", backend_status="simulated")
        backend.source_checkpoint.return_value = "empty-owned:trial"
        backend.rollback.return_value = {"verified": verified}

        def solve(plan, guard):
            for _ in range(6):
                guard()

        backend.solve_plan.side_effect = solve
        executor = SagaExecutor(store, backend)
        pin = executor.dry_run(layer="solve", plan=plan)["preview_sha256"]
        if segmented:
            store.transition_solve_job("job", "submit", grant_id=grant["grant_id"], preview_sha256=pin)
            store.transition_solve_job("job", "claim", worker="worker")
        with patch("omp_platform.jobs.supervision.worker_memory",
                   side_effect=[self.sample(i) for i in range(6)]) as measure:
            result = executor.execute(idempotency_key="job", layer="solve", plan=plan,
                                      preview_sha256=pin, worker="worker" if segmented else None)
        self.assertEqual(measure.call_count, 6)
        guard = backend.solve_plan.call_args.args[1]
        self.assertEqual(guard.resources()["peak_sampled_rss_bytes"], 4_500_000_000)
        self.assertEqual(result["status"], "rolled_back" if verified else "unknown-interrupted")
        tx, = store.list_transactions()
        self.assertEqual(tx["status"], result["status"])
        record = json.loads(tx["error_json"])["memory_budget"]
        self.assertEqual(record["limit_bytes"], 4_000_000_000)
        self.assertEqual([s["detached_processes"] for s in record["samples"]], [2, 3, 4, 5])
        for s in record["samples"]:
            self.assertEqual(s["rss_bytes"], s["tree_rss_bytes"]+s["detached_rss_bytes"])
            self.assertGreaterEqual(s["elapsed_s"], 0)
        with store._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE action='sample'").fetchone()[0], 0)

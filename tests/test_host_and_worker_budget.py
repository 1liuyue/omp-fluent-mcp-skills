"""Host RAM reserve, detached worker RSS accounting, and memory-budget evidence preservation."""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import psutil

from omp_platform.jobs import supervision as budget
from omp_platform.jobs.process_memory import worker_memory
from omp_platform.jobs.supervision import MemoryBudgetExceeded, check_budget
from omp_platform.store import RunStore, RunStoreError
from omp_platform.tx import SagaExecutor, CaseSpecIR, CompiledTransactionPlan, PatchOp
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT


class HostReserve(unittest.TestCase):
    def setUp(self):
        self.root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("OMP_FLUENT_MIN_AVAILABLE_RAM_GB", None)
        self.host = self.enterContext(patch.object(budget.psutil, "virtual_memory")).return_value
        self.slots = self.enterContext(patch.object(budget, "reserved_workstation_resources",
                                                    return_value={"reserved_ram_gb": 0.5}))
        self.memory = self.enterContext(patch.object(budget, "worker_memory", return_value={"rss_bytes": 100}))
        self.limits = dict(max_cores=4, max_ram_gb=6)

    def test_advisory_and_launch_share_one_byte_threshold_with_other_slot_and_cell_estimate(self):
        self.host.available = 5_600_000_000

        def preview():
            return budget.host_budget_advisory(self.root, self.limits, cell_count=250_000)

        ok = preview()
        self.assertTrue(ok["would_pass_admission"])
        self.assertEqual((ok["min_available_ram_gb"], ok["effective_available_ram_gb"], ok["admission_floor_gb"]), (1, 4.1, 4.1))
        budget.check_budget(self.root, self.limits, 0, admission=True, cell_count=250_000)
        self.assertEqual(budget.host_budget_advisory(self.root, self.limits, cell_count=250_001)["admission_shortfall_bytes"], 1_200)
        self.host.available -= 1
        low = preview()
        self.assertFalse(low["would_pass_admission"])
        self.assertEqual(low["admission_shortfall_bytes"], 1)
        with self.assertRaisesRegex(RunStoreError, "^insufficient_available_memory$"):
            budget.check_budget(self.root, self.limits, 0, admission=True, cell_count=250_000)
        self.memory.assert_called_once()

    def test_runtime_uses_live_available_once_and_preserves_separate_worker_cap(self):
        self.host.available = 1_000_000_000
        self.assertEqual(budget.check_budget(self.root, self.limits, 1)[0], 100)
        self.memory.return_value = {"rss_bytes": 6_000_000_001}
        with self.assertRaises(budget.MemoryBudgetExceeded):
            budget.check_budget(self.root, self.limits, 2)
        self.host.available -= 1
        for limits in [self.limits, {}]:
            with self.assertRaisesRegex(RunStoreError, "host_memory_reserve_breached: available_bytes=999999999"):
                budget.check_budget(self.root, limits, 3)
        self.slots.assert_not_called()

    def test_no_worker_cap_still_reserves_host_memory_and_invalid_config_fails_closed(self):
        self.host.available = 1_200_000_000
        os.environ["OMP_FLUENT_MIN_AVAILABLE_RAM_GB"] = "1.25"
        preview = budget.host_budget_advisory(self.root, {})
        self.assertEqual((preview["admission_floor_gb"], preview["admission_shortfall_bytes"]), (2.2, 2_750_000_000))
        with self.assertRaisesRegex(RunStoreError, "insufficient_available_memory"):
            budget.check_budget(self.root, {}, 0, admission=True)
        with self.assertRaisesRegex(RunStoreError, "reserve_bytes=1250000000"):
            budget.check_budget(self.root, {}, 1)
        for value in ("", "NaN", "inf", "-1", "0", "0.999999999", "1e300", "invalid"):
            os.environ["OMP_FLUENT_MIN_AVAILABLE_RAM_GB"] = value
            with self.subTest(value=value), self.assertRaisesRegex(RunStoreError, "invalid_min_available_ram_gb"):
                budget.host_budget_advisory(self.root, {})
            with self.assertRaisesRegex(RunStoreError, "invalid_min_available_ram_gb"):
                budget.check_budget(self.root, {}, 1)

    def test_disk_preview_does_not_round_shortfall_to_zero(self):
        self.host.available = 8_000_000_000
        with patch.object(budget.shutil, "disk_usage") as disk:
            disk.return_value.free = 1_999_999_999
            limits = dict(min_free_disk_gb=2)
            self.assertFalse(budget.host_budget_advisory(self.root, limits)["would_pass_admission"])
            with self.assertRaisesRegex(RunStoreError, "insufficient_disk"):
                budget.check_budget(self.root, limits, 0, admission=True)


class WorkerMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.work = self.root / "_fluent_cwd"
        self.work.mkdir()
        self.owner = self.proc(1, "python.exe", 10, 100)
        self.host = self.proc(2, "3ddp_host/fl2420.exe", 11, 200)
        self.proxy = self.proc(3, "bin/hydra_pmi_proxy.exe", 12, 30)
        self.rank = self.proc(4, "3ddp_node/fl_mpi2420.exe", 13, 400)
        self.rank2 = self.proc(5, "3ddp_node/fl_mpi2420.exe", 13, 500)
        self.owner.children = lambda recursive: [self.host]

    def proc(self, pid, path, start, size):
        return SimpleNamespace(pid=pid, name=lambda: Path(path).name, exe=lambda: str(self.root / path),
                               create_time=lambda: start, memory_info=lambda: SimpleNamespace(rss=size),
                               cwd=lambda: str(self.work), parent=lambda: self.proxy)

    def test_four_rank_topology_counted_by_identity_with_deduplication(self):
        self.owner.children = lambda recursive: [self.host, self.rank]
        ranks = [self.rank, self.rank2, self.proc(6, "3ddp_node/fl_mpi2420.exe", 14, 120),
                 self.proc(7, "3ddp_node/fl_mpi2420.exe", 14, 140)]
        with patch.object(psutil, "process_iter", return_value=[*ranks, self.rank2]):
            result = worker_memory(self.root, self.owner, windows=True)
        self.assertEqual((result["tree_rss_bytes"], result["detached_processes"], result["rss_bytes"]), (700, 4, 1490))

    def test_foreign_stale_wrong_install_and_other_proxy_excluded(self):
        other = self.proc(6, "3ddp_node/fl_mpi2420.exe", 13, 7)
        other.cwd = lambda: str(self.root / "different")
        self.rank2.parent = lambda: self.owner
        stale = self.proc(8, "3ddp_node/fl_mpi2420.exe", 9, 55)
        mismatch = self.proc(9, "2ddp_node/fl_mpi2420.exe", 12, 8)
        unseen = self.proc(10, "3ddp_node/fl_mpi2420.exe", 12, 8)
        unseen.cwd = self.denied
        with patch.object(psutil, "process_iter", return_value=[other, self.rank2, stale, mismatch, unseen]):
            self.assertEqual(worker_memory(self.root, self.owner, windows=True)["rss_bytes"], 300)

    @staticmethod
    def denied():
        raise psutil.AccessDenied(4)

    def test_skip_search_for_non_windows_and_non_solver_processes(self):
        with patch.object(psutil, "process_iter") as scan:
            worker_memory(self.root, self.owner, windows=False)
            self.owner.children = lambda recursive: []
            worker_memory(self.root, self.owner, windows=True)
            scan.assert_not_called()

    def test_known_rank_read_failure_is_not_zero(self):
        self.rank.memory_info = self.denied
        with patch.object(psutil, "process_iter", return_value=[self.rank]):
            with self.assertRaises(psutil.AccessDenied):
                worker_memory(self.root, self.owner, windows=True)

    @patch.object(psutil, "virtual_memory", new=Mock(return_value=SimpleNamespace(available=8_000_000_000)))
    def test_aggregate_controls_hard_limit(self):
        def sample(root, owner):
            return worker_memory(root, owner, windows=True)
        with (patch.object(psutil, "Process", return_value=self.owner),
              patch.object(psutil, "process_iter", return_value=[self.rank, self.rank2]),
              patch("omp_platform.jobs.supervision.worker_memory", side_effect=sample)):
            with self.assertRaisesRegex(RunStoreError, "sampled_rss_bytes=1230, limit_bytes=1000"):
                check_budget(self.root, {"max_ram_gb": .000001}, 0)
            self.assertEqual(check_budget(self.root, {"max_ram_gb": .000002}, 0)[0], 1230)


class BudgetEvidence(unittest.TestCase):
    @staticmethod
    def sample(count):
        tree, extra = 2_000_000_000, count * 500_000_000
        return dict(tree_processes=3, tree_rss_bytes=tree, detached_processes=count,
                    detached_rss_bytes=extra, rss_bytes=tree + extra)

    @patch.object(psutil, "virtual_memory", new=Mock(return_value=SimpleNamespace(available=8_000_000_000)))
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
        grant = store.get_active_grant()
        intent = CaseSpecIR.from_raw({"resource_limits": {"max_ram_gb": 4, "min_free_disk_gb": .001}})
        plan = CompiledTransactionPlan(intent, {"solve_spec": True},
                                       [PatchOp("load_mesh", 0, {}), PatchOp("solve_stage", 1, {})],
                                       {}, {"overall_verdict": MECHANICAL_MAX_VERDICT.value}, {})
        backend = Mock(backend_name="unit", backend_status="simulated")
        backend.source_checkpoint.return_value = "empty-owned:trial"
        backend.rollback.return_value = {"verified": verified, "checkpoint_ref": "empty-owned:trial"}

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
        control = backend.solve_plan.call_args.args[1]
        self.assertFalse(any(hasattr(control, attr) for attr in ("store", "grant", "journal", "resources")))
        self.assertEqual(result["status"], "rolled_back" if verified else "unknown-interrupted")
        tx, = store.list_transactions()
        self.assertEqual((tx["status"], tx["checkpoint_ref"]), (result["status"], "empty-owned:trial"))
        if verified:
            self.assertEqual(tx["outcome"], "rollback_verified")
        record = json.loads(tx["error_json"])["memory_budget"]
        self.assertEqual((max(row["rss_bytes"] for row in record["samples"]), record["limit_bytes"]), (4_500_000_000, 4_000_000_000))
        self.assertEqual([s["detached_processes"] for s in record["samples"]], [2, 3, 4, 5])
        with store._connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE action='sample'").fetchone()[0], 0)

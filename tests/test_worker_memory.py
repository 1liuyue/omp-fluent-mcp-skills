"""Worker RSS must include detached local Hydra ranks without crossing run ownership."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import psutil

from omp_platform.jobs.process_memory import worker_memory
from omp_platform.jobs.supervision import check_budget
from omp_platform.store import RunStoreError


class WorkerMemoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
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
        self.assertEqual(result["tree_rss_bytes"], 700)
        self.assertEqual(result["detached_processes"], 4)
        self.assertEqual(result["rss_bytes"], 1490)

    def test_foreign_stale_wrong_install_and_other_proxy_excluded(self):
        other = self.proc(6, "3ddp_node/fl_mpi2420.exe", 13, 7)
        other.cwd = lambda: str(self.root / "different")
        self.rank2.parent = lambda: self.owner
        stale = self.proc(8, "3ddp_node/fl_mpi2420.exe", 9, 55)
        mismatch = self.proc(9, "2ddp_node/fl_mpi2420.exe", 12, 8)
        unseen = self.proc(10, "3ddp_node/fl_mpi2420.exe", 12, 8)
        unseen.cwd = self.denied
        with patch.object(psutil, "process_iter", return_value=[other, self.rank2, stale, mismatch, unseen]):
            result = worker_memory(self.root, self.owner, windows=True)
        self.assertEqual(result["rss_bytes"], 300)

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

    def test_aggregate_controls_hard_limit(self):
        def sample(root, owner):
            return worker_memory(root, owner, windows=True)
        with (patch.object(psutil, "Process", return_value=self.owner),
              patch.object(psutil, "process_iter", return_value=[self.rank, self.rank2]),
              patch("omp_platform.jobs.supervision.worker_memory", side_effect=sample)):
            with self.assertRaisesRegex(RunStoreError, "sampled_rss_bytes=1230, limit_bytes=1000"):
                check_budget(self.root, {"max_ram_gb": .000001}, 0)
            self.assertEqual(check_budget(self.root, {"max_ram_gb": .000002}, 0)[0], 1230)

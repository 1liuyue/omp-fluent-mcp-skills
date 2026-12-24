"""Regression tests for v9 production hardening (trn parser, UDF path gate, cleanup DAG protection, Server RLock)."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from omp_platform.post.trn_parser import parse_fluent_trn
from omp_platform.project.cleanup import cleanup_run
from omp_platform.store import RunStore, sha256_file
from omp_platform.tx.udf import check_udf_build_path
from pyfluent_mcp_compat.server import OmpMcpServer


class V9ProductionHardeningTests(unittest.TestCase):
    def test_trn_parser_detects_fatal_signals_gbk_and_exact_non_finite_count(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            trn = Path(tmp) / "crash.trn"
            lines = [
                "Auto-Transcript Start Time: 16:54:02, 24 Dec 2026 中国标准时间\n",
                "  iter  continuity  x-velocity  y-velocity  energy     time/iter\n",
            ]
            # 12 non-finite rows (exceeds _MAX_NON_FINITE_FLAGS=10)
            for idx in range(1, 13):
                lines.append(f"  {idx}  1.0e-01  NaN  1.0e-02  1.0e-03  0:00:01\n")
            lines.extend(
                [
                    "Error: Negative cell volume detected in zone 4\n",
                    "FlexNet Licensing error:-15,570\n",
                    "Error: host_to_node communication lost\n",
                ]
            )
            trn.write_bytes("".join(lines).encode("gb18030"))
            parsed = parse_fluent_trn(trn)
            self.assertEqual(parsed["non_finite_row_count"], 12)
            self.assertEqual(parsed["fatal_signals"]["negative_cell_volume"], 1)
            self.assertEqual(parsed["fatal_signals"]["license_lost"], 1)
            self.assertEqual(parsed["fatal_signals"]["mpi_host_node_error"], 1)
            self.assertEqual(parsed["continuity_diagnostic"]["status"], "diverged")

    def test_check_udf_build_path_blocks_spaces_non_ascii_and_long_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ok_dir = Path(tmp) / "udf_ok"
            ok_dir.mkdir()
            self.assertEqual(check_udf_build_path(ok_dir), ok_dir.resolve())

            with self.assertRaisesRegex(ValueError, "udf_build_path_contains_whitespace"):
                check_udf_build_path(Path(tmp) / "has space")

            with self.assertRaisesRegex(ValueError, "udf_build_path_non_ascii"):
                check_udf_build_path(Path(tmp) / "中文目录")

            with self.assertRaisesRegex(ValueError, "udf_build_path_too_long"):
                check_udf_build_path(ok_dir, max_length=5)

    def test_cleanup_run_protects_parent_checkpoints_referenced_by_child_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runs_root = Path(tmp) / "runs"
            parent_dir = runs_root / "run-parent"
            child_dir = runs_root / "run-child"

            p_store = RunStore(parent_dir)
            p_store.init_run(decision="parent run", run_id="run-parent")
            ckpt_dir = parent_dir / "solve" / "checkpoints"
            ckpt_dir.mkdir(parents=True, exist_ok=True)
            ckpt_ref = ckpt_dir / "step100.cas.h5"
            ckpt_ref.write_bytes(b"referenced-by-child")
            ckpt_old = ckpt_dir / "step050.cas.h5"
            ckpt_old.write_bytes(b"unreferenced-old")

            final_dir = parent_dir / "solve" / "final"
            final_dir.mkdir(parents=True, exist_ok=True)
            final_cas = final_dir / "final.cas.h5"
            final_cas.write_bytes(b"final-cas")
            p_store.register_artifact(path=final_cas, role="final_case", producer="test")

            c_store = RunStore(child_dir)
            c_store.init_run(
                decision="child branch",
                run_id="run-child",
                parent_run_id="run-parent",
                parent_checkpoint_sha256=sha256_file(ckpt_ref),
            )

            res = cleanup_run(parent_dir, dry_run=False, keep_latest_checkpoints=0)
            self.assertEqual(res["status"], "cleaned")
            self.assertTrue(ckpt_ref.is_file())
            self.assertFalse(ckpt_old.is_file())

    def test_mcp_server_has_reentrant_call_lock_for_concurrent_calls(self) -> None:
        server = OmpMcpServer(backend_mode="fake")
        self.assertIsNotNone(getattr(server, "_call_lock", None))
        errors: list[Exception] = []

        def _worker():
            try:
                for _ in range(5):
                    out = server.call_tool("env_probe", {})
                    self.assertEqual(out["status"], "ok")
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=_worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()

"""M0 Walking Skeleton end-to-end and fault-injection tests."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from omp_fluent_mcp.cli import run_doctor, run_walk_m0
from omp_platform.store import SCHEMA_USER_VERSION, RunStore, RunStoreError
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.backends import FakeFluentBackend
from pyfluent_mcp_compat.server import OmpMcpServer

ROOT = Path(__file__).resolve().parents[1]


class M0VerticalSliceTests(unittest.TestCase):
    def test_full_m0_vertical_slice_and_projections(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "m0-run-01"
            res = run_walk_m0(run_dir)

            self.assertIn(res["doctor_overall"], {"OK", "DEGRADED"})
            self.assertEqual(res["transaction"]["status"], "committed")
            self.assertEqual(res["transaction"]["verdict"], Verdict.EVIDENCE_COMPLETE.value)
            self.assertEqual(res["transaction"]["readback"]["velocity_m_s"], 2.5)
            self.assertEqual(res["save_reload"]["status"], "committed")
            self.assertTrue(res["save_reload"]["readback"]["reloaded"]["finite_ok"])
            self.assertEqual(res["report"]["status"], "ok")

            # Verify SQLite PRAGMA user_version and projections
            db_path = run_dir / ".evidence" / "state.db"
            self.assertTrue(db_path.is_file())
            conn = sqlite3.connect(str(db_path))
            try:
                user_ver = conn.execute("PRAGMA user_version").fetchone()[0]
                self.assertEqual(user_ver, SCHEMA_USER_VERSION)
            finally:
                conn.close()

            run_json = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
            manifest_json = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(run_json["schema_version"], 1)
            self.assertEqual(manifest_json["schema_version"], 1)
            self.assertEqual(run_json["unresolved_transactions"], [])
            snapshot = run_dir / "solve" / "snapshots" / res["save_reload"]["tx_id"]
            self.assertTrue((snapshot / "final.cas.h5").is_file())
            self.assertTrue((snapshot / "final.dat.h5").is_file())
            self.assertTrue((snapshot / "reload-receipt.json").is_file())
            self.assertFalse((run_dir / "solve" / "final" / "final.cas.h5").exists())
            self.assertTrue((run_dir / "result" / "report.md").is_file())

            # Events seq strictly monotonic
            events = [
                json.loads(line)
                for line in (run_dir / ".evidence" / "events.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            seqs = [e["seq"] for e in events]
            self.assertEqual(seqs, list(range(1, len(seqs) + 1)))

    def test_mcp_cannot_self_approve_grant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "m0-grant-check"
            srv = OmpMcpServer(backend_mode="fake")
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "grant test"})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "frame"})

            # Attempting self-approval via MCP must be rejected
            bad = srv.call_tool("grant_manage", {"run_dir": str(run_dir), "action": "approve"})
            self.assertEqual(bad["error_code"], "self_approval_forbidden")

            # Proposing without out-of-band CLI approval still blocks cfd_transaction
            srv.call_tool("grant_manage", {"run_dir": str(run_dir), "action": "propose", "scope": "write-approved"})
            srv.call_tool("connect", {})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            patch = {"boundary": "feed", "velocity_m_s": 3.0}
            prev = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch})
            denied = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "k-denied",
                    "patch": patch,
                    "preview_sha256": prev["preview_sha256"],
                },
            )
            self.assertEqual(denied["error_code"], "permission_denied")

    def test_fault_injection_verified_rollback_and_unknown_interrupted_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "m0-faults"
            backend = FakeFluentBackend(fail_readback=True)
            srv = OmpMcpServer(backend=backend)
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "fault test"})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "frame"})
            prop = srv.call_tool("grant_manage", {"run_dir": str(run_dir), "action": "propose", "scope": "write-approved"})
            store = RunStore(run_dir)
            store.approve_grant_oob(nonce=prop["challenge_nonce"], grantor="tester")

            srv.call_tool("connect", {})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})

            # 1) Readback mismatch triggers verified rollback -> solver state restored
            patch1 = {"boundary": "feed", "velocity_m_s": 9.9}
            p1 = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch1})
            r1 = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "k-rb",
                    "patch": patch1,
                    "preview_sha256": p1["preview_sha256"],
                },
            )
            self.assertEqual(r1["status"], "rolled_back")
            self.assertEqual(backend.read_state()["velocity_m_s"], 1.0)

            # 2) Post-apply crash enters unknown-interrupted and freezes subsequent writes
            backend.fail_readback = False
            patch2 = {"boundary": "feed", "velocity_m_s": 4.2}
            p2 = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch2})
            r2 = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "k-crash",
                    "patch": patch2,
                    "preview_sha256": p2["preview_sha256"],
                    "simulate_crash_after_apply": True,
                },
            )
            self.assertEqual(r2["status"], "unknown-interrupted")
            self.assertEqual(r2["verdict"], Verdict.BLOCKED.value)

            # Subsequent write must be frozen
            p3 = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": {"iterations": 5}})
            r3 = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "k-after-crash",
                    "patch": {"iterations": 5},
                    "preview_sha256": p3["preview_sha256"],
                },
            )
            self.assertEqual(r3["status"], "error")
            self.assertIn("unknown-interrupted", r3["message"])

            # Explicit out-of-band recover-tx unlocks writes
            rec = store.recover_transaction(tx_id=r2["tx_id"], resolution="reconciled", operator="tester")
            self.assertEqual(rec["status"], "committed")
            r4 = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "k-after-recover",
                    "patch": {"iterations": 5},
                    "preview_sha256": p3["preview_sha256"],
                },
            )
            self.assertEqual(r4["status"], "committed")

    def test_multi_session_layer_isolation_and_read_anywhere(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "m0-sessions"
            srv_a = OmpMcpServer(session_id="stdio-a", backend_mode="fake")
            srv_b = OmpMcpServer(session_id="stdio-b", backend_mode="fake")
            srv_a.call_tool("create_run", {"run_dir": str(run_dir), "decision": "isolation test"})
            srv_a.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            srv_b.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "frame"})

            # Session B can still call read-only tools freely
            st_b = srv_b.call_tool("run_status", {"run_dir": str(run_dir)})
            self.assertEqual(st_b["status"], "ok")
            self.assertEqual(st_b["active_layer"], "frame")

            # Session B is blocked from solve writes, while Session A stays in solve
            blk = srv_b.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": {"iterations": 1}})
            self.assertEqual(blk["error_code"], "layer_blocked")
            self.assertEqual(blk["suggested_layer"], "solve")

            ok_a = srv_a.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": {"iterations": 1}})
            self.assertEqual(ok_a["status"], "preview")

    def test_storage_unc_rejection_and_synced_folder_fallback(self) -> None:
        with self.assertRaises(RunStoreError):
            RunStore(r"\\fileserver\share\bad-run")

        with tempfile.TemporaryDirectory() as tmp:
            od_dir = Path(tmp) / "OneDrive" / "synced-run"
            meta = RunStore(od_dir).init_run(decision="sync folder test")
            self.assertEqual(meta["journal_mode"], "DELETE")
            self.assertIsNotNone(meta["journal_warning"])

    def test_cli_doctor_and_walk_m0_subprocess(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        doc = subprocess.run(
            [sys.executable, "-m", "omp_fluent_mcp.cli", "doctor", "--json"],
            cwd=ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        parsed = json.loads(doc.stdout)
        self.assertIn(parsed["overall"], {"OK", "DEGRADED"})
        self.assertEqual(parsed["package"], "omp-fluent-mcp")
        self.assertEqual(run_doctor()["package"], "omp-fluent-mcp")

    def test_idempotency_conflict_and_rollback_failure_and_mesh_scope_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run_dir = Path(tmp) / "m0-edge"
            backend = FakeFluentBackend()
            srv = OmpMcpServer(backend=backend)
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "edge audit"})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "frame"})
            prop = srv.call_tool("grant_manage", {"run_dir": str(run_dir), "action": "propose", "scope": "write-approved"})

            # solve_control must be blocked before out-of-band grant approval
            srv.call_tool("connect", {})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            sc_denied = srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "save_reload"})
            self.assertEqual(sc_denied["error_code"], "permission_denied")

            store = RunStore(run_dir)
            store.approve_grant_oob(nonce=prop["challenge_nonce"], grantor="auditor")

            # L2 (mesh) must reject solve-scoped cfd_transaction
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "mesh"})
            mesh_blk = srv.call_tool(
                "cfd_transaction",
                {"run_dir": str(run_dir), "dry_run": True, "patch_scope": "solve", "patch": {"iterations": 2}},
            )
            self.assertEqual(mesh_blk["error_code"], "layer_blocked")

            # Switch to solve, commit once, verify idempotent replay vs conflict
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            p1 = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": {"iterations": 3}})
            c1 = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "same-key",
                    "patch": {"iterations": 3},
                    "preview_sha256": p1["preview_sha256"],
                },
            )
            self.assertEqual(c1["status"], "committed")
            replay = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "same-key",
                    "patch": {"iterations": 3},
                    "preview_sha256": p1["preview_sha256"],
                },
            )
            self.assertTrue(replay["duplicate"])

            p_diff = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": {"iterations": 9}})
            conflict = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "same-key",
                    "patch": {"iterations": 9},
                    "preview_sha256": p_diff["preview_sha256"],
                },
            )
            self.assertEqual(conflict["error_code"], "idempotency_conflict")

            # Unverified rollback (fail_apply + fail_rollback) -> unknown-interrupted
            backend.fail_apply = True
            backend.fail_rollback = True
            rb_fail = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "rb-fail-key",
                    "patch": {"iterations": 9},
                    "preview_sha256": p_diff["preview_sha256"],
                },
            )
            self.assertEqual(rb_fail["status"], "unknown-interrupted")
            busy, _, _ = store.checkpoint_wal()
            self.assertEqual(busy, 0)

    def test_cross_stage_path_confinement_spec_precheck_and_cli_config(self) -> None:
        from omp_fluent_mcp.cli import main as cli_main
        from omp_platform.tx import freeze_spec_snapshot

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            allowed = root / "allowed"
            allowed.mkdir()
            outside = root / "outside"
            outside.mkdir()

            srv = OmpMcpServer(allowed_roots=[allowed], backend_mode="fake")
            esc = srv.call_tool("create_run", {"run_dir": str(outside / "bad"), "decision": "escape"})
            self.assertEqual(esc["error_code"], "path_security_error")

            run_dir = allowed / "spec-run"
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "spec precheck"})
            spec_file = root / "project.json"
            spec_file.write_text(
                json.dumps(
                    {
                        "regime": {"energy": False, "compressible": False},
                        "fluid": {"density_kg_m3": 1.0},
                        "inlet_boundary": "inlet",
                        "target_mass_flow_kg_s": 0.5,
                        "tolerances": {"mass_flow_rel_tol": 0.02},
                    }
                ),
                encoding="utf-8",
            )
            freeze_spec_snapshot(spec_file, run_dir)
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            blk = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": True,
                    "patch": {"boundary": "inlet", "velocity_m_s": 20.0},
                    "boundary_areas": {"inlet": 0.1},
                },
            )
            self.assertEqual(blk["error_code"], "spec_precheck_blocked")
            self.assertEqual(blk["spec_precheck"]["repairs"][0]["suggested_value"], 5.0)

            cfg_path = root / "config.toml"
            fake_pv = root / "pvpython.exe"
            fake_pv.write_text("", encoding="utf-8")
            rc = cli_main(["config", "--config-path", str(cfg_path), "--pvpython", str(fake_pv)])
            self.assertEqual(rc, 0)
            doc = run_doctor(config_path=cfg_path)
            pv_check = [c for c in doc["checks"] if c["name"] == "paraview_pvpython"][0]
            self.assertEqual(pv_check["status"], "available")

            # Stale / missing configured path must honestly report unavailable
            rc_bad = cli_main(["config", "--config-path", str(cfg_path), "--pvpython", str(root / "nonexistent_pvpython")])
            self.assertEqual(rc_bad, 0)
            doc_bad = run_doctor(config_path=cfg_path)
            pv_bad = [c for c in doc_bad["checks"] if c["name"] == "paraview_pvpython"][0]
            self.assertEqual(pv_bad["status"], "unavailable")
            self.assertIn("not found", pv_bad["detail"])

    def test_phase2_consistency_audit_and_cli_regressions(self) -> None:
        import contextlib
        import io

        from omp_fluent_mcp.cli import main as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run_dir = root / "p2-run"
            store = RunStore(run_dir)
            store.init_run(decision="phase2 consistency test")

            # 1. recover_transaction clears BLOCKED on solve_integrity gate
            tx_row, _ = store.begin_transaction(
                idempotency_key="p2-tx-1",
                layer="solve",
                preview_sha256="a" * 64,
                request={"patch": {"iterations": 1}},
            )
            store.finalize_transaction(tx_id=tx_row["tx_id"], status="unknown-interrupted")
            gates_blocked = {g["gate_id"]: g for g in store.list_gates()}
            self.assertEqual(gates_blocked["solve_integrity"]["verdict"], Verdict.BLOCKED.value)

            store.recover_transaction(tx_id=tx_row["tx_id"], resolution="reconciled", operator="lead-eng")
            gates_rec = {g["gate_id"]: g for g in store.list_gates()}
            self.assertEqual(gates_rec["solve_integrity"]["verdict"], Verdict.EVIDENCE_COMPLETE.value)
            self.assertEqual(gates_rec["solve_integrity"]["approver"], "lead-eng")
            self.assertEqual(gates_rec["solve_integrity"]["approval_method"], "oob-recover-tx")

            # 2. CLI gate approve persists approver & approval_method columns cleanly
            rc = cli_main(
                [
                    "gate",
                    "approve",
                    str(run_dir),
                    "--gate",
                    "delivery",
                    "--verdict",
                    Verdict.PASS.value,
                    "--reviewer",
                    "chief-cfd",
                    "--reason",
                    "all physical checks passed",
                ]
            )
            self.assertEqual(rc, 0)
            gates_after = {g["gate_id"]: g for g in store.list_gates()}
            self.assertEqual(gates_after["delivery"]["verdict"], Verdict.PASS.value)
            self.assertEqual(gates_after["delivery"]["approver"], "chief-cfd")
            self.assertEqual(gates_after["delivery"]["approval_method"], "oob-cli")
            self.assertEqual(gates_after["delivery"]["reason"], "all physical checks passed")

            # 3. CLI grant approve with invalid nonce emits structured JSON error (no traceback)
            err_buf = io.StringIO()
            with contextlib.redirect_stderr(err_buf):
                rc_err = cli_main(["grant", "approve", str(run_dir), "--nonce", "bad-nonce", "--grantor", "human"])
            self.assertEqual(rc_err, 1)
            err_obj = json.loads(err_buf.getvalue())
            self.assertEqual(err_obj["status"], "error")
            self.assertEqual(err_obj["error_code"], "RunStoreError")


if __name__ == "__main__":
    unittest.main()

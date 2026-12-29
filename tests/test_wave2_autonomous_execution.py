"""Regression tests for Wave 2: autonomous AI execution within hard engineering guardrails."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

import numpy as np

from omp_platform.post import finite_stats
from omp_platform.project import init_project, init_project_run, register_input_file
from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.backends import FakeFluentBackend
from pyfluent_mcp_compat.catalog import TOOL_CATALOG
from pyfluent_mcp_compat.server import OmpMcpServer


class TestWave2AutonomousExecution(unittest.TestCase):
    def test_autonomous_mcp_end_to_end_without_grant_or_oob(self) -> None:
        self.assertEqual(len(TOOL_CATALOG), 31)
        self.assertNotIn("grant_manage", {s.name for s in TOOL_CATALOG})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "r-auto-01"
            srv = OmpMcpServer(backend=FakeFluentBackend(), allowed_roots=[root])

            created = srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "Autonomous Wave 2 test"})
            self.assertEqual(created["status"], "ok")

            status = srv.call_tool("run_status", {"run_dir": str(run_dir)})
            self.assertEqual(status["status"], "ok")
            self.assertEqual(status["task"]["mode"], "autonomous")
            self.assertTrue(status["task"]["executable"])
            self.assertEqual(status["active_grant"]["grant_id"], "autonomous")
            self.assertTrue({"mesh", "solve", "udf", "recover", "deliver", "qualify"}.issubset(
                status["active_grant"]["allow_actions"]
            ))

            # Connect, preview, commit, save_reload, disconnect, report — zero OOB or grant steps.
            self.assertEqual(srv.call_tool("connect", {"run_dir": str(run_dir)})["status"], "ok")
            self.assertEqual(srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})["status"], "ok")

            patch = {"boundary": "inlet", "velocity_m_s": 3.2, "iterations": 15}
            preview = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch})
            self.assertEqual(preview["status"], "preview")

            committed = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "auto-tx-1",
                    "preview_sha256": preview["preview_sha256"],
                    "patch": patch,
                },
            )
            self.assertEqual(committed["status"], "committed")

            snap = srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "save_reload"})
            self.assertEqual(snap["status"], "preview")
            saved = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "auto-snap-1",
                    "preview_sha256": snap["preview_sha256"],
                    "patch": snap["patch"],
                },
            )
            self.assertEqual(saved["status"], "committed")
            self.assertEqual(srv.call_tool("disconnect", {})["status"], "ok")

            self.assertEqual(srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})["status"], "ok")
            report = srv.call_tool("report_build", {"run_dir": str(run_dir)})
            self.assertEqual(report["status"], "ok")
            self.assertTrue(Path(report["report_path"]).is_file())

            gate = srv.call_tool(
                "approve_gate",
                {
                    "run_dir": str(run_dir),
                    "gate_id": "delivery",
                    "verdict": Verdict.EVIDENCE_COMPLETE.value,
                    "reason": "Report generated and verified",
                },
            )
            self.assertEqual(gate["status"], "ok")
            self.assertEqual(gate["gate"]["verdict"], Verdict.EVIDENCE_COMPLETE.value)

    def test_autonomous_recover_tx_unfreezes_interrupted_and_protects_live_owner(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "r-rec-01"
            srv = OmpMcpServer(backend=FakeFluentBackend(), allowed_roots=[root])
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "Crash recovery test"})
            srv.call_tool("connect", {"run_dir": str(run_dir)})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})

            patch = {"boundary": "inlet", "velocity_m_s": 2.0, "iterations": 5}
            preview = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch})
            crashed = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "crash-tx-1",
                    "preview_sha256": preview["preview_sha256"],
                    "patch": patch,
                    "simulate_crash_after_apply": True,
                },
            )
            self.assertEqual(crashed["status"], "unknown-interrupted")
            tx_id = crashed["tx_id"]

            # Hard guardrail: writes remain strictly frozen while unknown-interrupted exists.
            blocked = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "after-crash-1",
                    "preview_sha256": preview["preview_sha256"],
                    "patch": patch,
                },
            )
            self.assertEqual(blocked["error_code"], "writes_frozen_interrupted")

            # Autonomous MCP recovery unfreezes unknown-interrupted directly.
            recovered = srv.call_tool(
                "recover_tx",
                {
                    "run_dir": str(run_dir),
                    "tx_id": tx_id,
                    "resolution": "rollback-verified",
                    "operator": "autonomous-agent",
                },
            )
            self.assertEqual(recovered["status"], "ok")
            self.assertEqual(recovered["resolution"], "rollback-verified")

            # Subsequent write now proceeds cleanly.
            committed = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "after-recover-1",
                    "preview_sha256": preview["preview_sha256"],
                    "patch": patch,
                },
            )
            self.assertEqual(committed["status"], "committed")

            # Hard guardrail: a pending tx owned by a LIVE process MUST NOT be forcibly resolved!
            store = RunStore(run_dir)
            pending_tx, _ = store.begin_transaction(
                idempotency_key="live-pending-1",
                layer="solve",
                preview_sha256=preview["preview_sha256"],
                request={"patch": patch},
                grant_id="autonomous",
            )
            refused = srv.call_tool(
                "recover_tx",
                {
                    "run_dir": str(run_dir),
                    "tx_id": pending_tx["tx_id"],
                    "resolution": "mark-aborted",
                    "operator": "autonomous-agent",
                },
            )
            self.assertEqual(refused["status"], "error")
            self.assertEqual(refused["error_code"], "recover_tx_rejected")
            self.assertIn("Live owner", refused["message"])

    def test_hard_guardrails_immutable_inputs_and_path_confinement(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with self.assertRaises(PathSecurityError):
                resolve_confined_path(root / ".." / "escape.txt", [root])
            with self.assertRaises(PathSecurityError):
                resolve_confined_path(str(root / "file.txt:ads"), [root])

            srv = OmpMcpServer(backend=FakeFluentBackend(), allowed_roots=[root])
            bad_run = srv.call_tool("create_run", {"run_dir": str(root / "inputs" / "evil"), "decision": "bad"})
            self.assertEqual(bad_run["error_code"], "path_security_error")

            proj = init_project(root / "projects", "demo-guard", title="Guard Test")
            pdir = Path(proj["project_dir"])
            src = root / "prompt.txt"
            src.write_text("original task prompt\n", encoding="utf-8")
            reg = register_input_file(pdir, src, category="prompts")
            run = init_project_run(pdir, decision="Check immutable inputs")
            store = RunStore(run["run_dir"])
            self.assertTrue(store.verify_spec_snapshot_integrity()["ok"])

            # Tamper with an immutable input file -> verify_live_project & PASS gate fail-closed!
            from omp_platform.project.manager import ProjectError, verify_live_project

            (pdir / reg["rel_path"]).write_text("tampered prompt\n", encoding="utf-8")
            integrity = store.verify_spec_snapshot_integrity()
            with self.assertRaises(ProjectError):
                verify_live_project(store, integrity)
            with self.assertRaises(RunStoreError):
                store.set_gate(gate_id="inputs", verdict=Verdict.PASS, reason="Attempting tampered pass")

            # Tamper with spec-snapshot.json directly -> verify_spec_snapshot_integrity fails-closed!
            (Path(run["run_dir"]) / "input" / "spec-snapshot.json").write_text('{"tampered": true}\n', encoding="utf-8")
            self.assertFalse(store.verify_spec_snapshot_integrity()["ok"])

    def test_hard_guardrails_stop_task_and_honest_objective_gates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "r-guard-01"
            srv = OmpMcpServer(backend=FakeFluentBackend(), allowed_roots=[root])
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "Guardrails test"})
            store = RunStore(run_dir)

            # Objective gate check: PASS is rejected when solve/delivery evidence is missing!
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})
            blocked_pass = srv.call_tool(
                "approve_gate",
                {
                    "run_dir": str(run_dir),
                    "gate_id": "solve_integrity",
                    "verdict": Verdict.PASS.value,
                    "reason": "Trying to sign PASS without evidence",
                },
            )
            self.assertEqual(blocked_pass["status"], "error")
            self.assertEqual(blocked_pass["error_code"], "gate_blocked")

            # Honest data check: NaN is never coerced to 0.
            stats = finite_stats(np.array([1.0, float("nan"), 3.0]))
            self.assertEqual(stats["nan_count"], 1)
            self.assertEqual(stats["finite_count"], 2)
            self.assertAlmostEqual(stats["mean"], 2.0)

            # Emergency stop fence via stop-task (revoke_active_grant) blocks further writes!
            srv.call_tool("connect", {"run_dir": str(run_dir)})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            patch = {"boundary": "inlet", "velocity_m_s": 1.0, "iterations": 3}
            preview = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch})
            # Interrupt stops the task durably.
            interrupted = srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "interrupt"})
            self.assertEqual(interrupted["status"], "ok")
            self.assertFalse(store.task_status()["executable"])
            self.assertIsNone(store.get_active_grant())

            after_stop = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "after-stop-1",
                    "preview_sha256": preview["preview_sha256"],
                    "patch": patch,
                },
            )
            self.assertEqual(after_stop["status"], "error")
            self.assertEqual(after_stop["error_code"], "permission_denied")

    def test_stop_fence_precedes_legacy_active_grant_and_readonly_lock_blocks_writes(self) -> None:
        from omp_fluent_mcp.cli import main as cli_main
        from omp_platform.store._schema import utc_now

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # 1. Stop fence MUST win even if an older active grants row exists in SQLite.
            run_stop = root / "r-stop-order"
            store = RunStore(run_stop)
            store.init_run(run_id="r-stop-order", decision="stop order check")
            now = utc_now()
            with store._connect(write=True) as conn:
                conn.execute(
                    """INSERT INTO grants
                       (grant_id, scope, allow_actions_json, status, challenge_nonce,
                        proposed_by, grantor, approval_method, created_utc, activated_utc)
                       VALUES ('legacy-1', 'write-approved', '["read","solve","deliver"]',
                               'active', 'nonce-1', 'user', 'user', 'oob-cli', ?, ?)""",
                    (now, now),
                )
            self.assertEqual(store.get_active_grant()["grant_id"], "legacy-1")
            with store._connect(write=True) as conn:
                conn.execute(
                    """INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                       VALUES (?, 'solve', 'solve_control:interrupt', 'manual', 1, 'ok', '{}')""",
                    (now,),
                )
            self.assertIsNone(store.get_active_grant())

            # 2. Explicit read-only lock via CLI blocks MCP recover_tx, MCP approve_gate, and CLI gate approve.
            run_ro = root / "r-ro-lock"
            srv = OmpMcpServer(backend=FakeFluentBackend(), allowed_roots=[root])
            srv.call_tool("create_run", {"run_dir": str(run_ro), "decision": "readonly lock check"})
            srv.call_tool("connect", {"run_dir": str(run_ro)})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_ro), "layer": "solve"})
            patch = {"boundary": "inlet", "velocity_m_s": 1.0, "iterations": 2}
            prev = srv.call_tool("cfd_transaction", {"run_dir": str(run_ro), "dry_run": True, "patch": patch})
            crashed = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_ro),
                    "dry_run": False,
                    "idempotency_key": "ro-crash-1",
                    "preview_sha256": prev["preview_sha256"],
                    "patch": patch,
                    "simulate_crash_after_apply": True,
                },
            )
            self.assertEqual(crashed["status"], "unknown-interrupted")

            rc = cli_main(["lock-readonly", str(run_ro), "--reason", "audit hold"])
            self.assertEqual(rc, 0)
            ro_store = RunStore(run_ro)
            self.assertTrue(ro_store.is_read_only())
            self.assertEqual(ro_store.get_active_grant()["scope"], "read-only")

            rec_denied = srv.call_tool(
                "recover_tx",
                {
                    "run_dir": str(run_ro),
                    "tx_id": crashed["tx_id"],
                    "resolution": "rollback-verified",
                    "operator": "autonomous-agent",
                },
            )
            self.assertEqual(rec_denied["error_code"], "permission_denied")
            with self.assertRaisesRegex(RunStoreError, "read_only_locked"):
                ro_store.set_gate(gate_id="delivery", verdict=Verdict.UNKNOWN, reason="blocked by lock")

    def test_recover_tx_works_after_interrupt_and_refuses_live_external_process(self) -> None:
        from unittest.mock import patch as mock_patch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "r-int-rec"
            srv = OmpMcpServer(backend=FakeFluentBackend(), allowed_roots=[root])
            srv.call_tool("create_run", {"run_dir": str(run_dir), "decision": "interrupt then recover"})
            srv.call_tool("connect", {"run_dir": str(run_dir)})
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "solve"})
            patch = {"boundary": "inlet", "velocity_m_s": 1.5, "iterations": 4}
            prev = srv.call_tool("cfd_transaction", {"run_dir": str(run_dir), "dry_run": True, "patch": patch})
            crashed = srv.call_tool(
                "cfd_transaction",
                {
                    "run_dir": str(run_dir),
                    "dry_run": False,
                    "idempotency_key": "int-crash-1",
                    "preview_sha256": prev["preview_sha256"],
                    "patch": patch,
                    "simulate_crash_after_apply": True,
                },
            )
            self.assertEqual(crashed["status"], "unknown-interrupted")

            # Interrupt stops the task (get_active_grant() -> None).
            interrupted = srv.call_tool("solve_control", {"run_dir": str(run_dir), "action": "interrupt"})
            self.assertEqual(interrupted["status"], "ok")
            self.assertIsNone(RunStore(run_dir).get_active_grant())

            # If a live external solver process is still observed, recover_tx MUST refuse!
            with mock_patch.object(RunStore, "has_live_external_process", return_value=True):
                refused = srv.call_tool(
                    "recover_tx",
                    {
                        "run_dir": str(run_dir),
                        "tx_id": crashed["tx_id"],
                        "resolution": "rollback-verified",
                        "operator": "autonomous-agent",
                    },
                )
                self.assertEqual(refused["status"], "error")
                self.assertEqual(refused["error_code"], "recover_tx_rejected")
                self.assertIn("Live external process", refused["message"])

            # Once no live process remains, MCP recover_tx reconciles cleanly despite prior interrupt!
            recovered = srv.call_tool(
                "recover_tx",
                {
                    "run_dir": str(run_dir),
                    "tx_id": crashed["tx_id"],
                    "resolution": "rollback-verified",
                    "operator": "autonomous-agent",
                },
            )
            self.assertEqual(recovered["status"], "ok")
            self.assertEqual(recovered["resolution"], "rollback-verified")

    def test_gate_parity_allow_physical_pass_and_profile_drift_check(self) -> None:
        from unittest.mock import patch as mock_patch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            run_dir = root / "r-gate-par"
            store = RunStore(run_dir)
            store.init_run(run_id="r-gate-par", decision="gate parity")
            with self.assertRaisesRegex(RunStoreError, "physical_pass_not_allowed"):
                store.set_gate(
                    gate_id="delivery",
                    verdict=Verdict.PASS,
                    reason="blocked by flag",
                    allow_physical_pass=False,
                )

            # MCP approve_gate for PASS on a non-environment gate MUST also fetch current_profile.
            srv = OmpMcpServer(backend=FakeFluentBackend(), allowed_roots=[root])
            srv.call_tool("set_workflow_phase", {"run_dir": str(run_dir), "layer": "deliver"})
            with store._connect(write=True) as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO run_kv (key, value_json, updated_utc) VALUES ('spec_snapshot_sha256', ?, '2026-01-01T00:00:00Z')",
                    (json.dumps("a" * 64),),
                )
                conn.execute("UPDATE run_meta SET spec_sha256 = ? WHERE id = 1", ("b" * 64,))
            fake_anchor = {"ok": True, "anchored": False, "spec": {"source": {"dimension": 3}}}
            with (
                mock_patch.object(RunStore, "verify_spec_snapshot_integrity", return_value=fake_anchor),
                mock_patch("pyfluent_mcp_compat.handlers_deliver.capability_matrix", return_value={"profile": "v242"}) as cap,
                mock_patch.object(RunStore, "set_gate", return_value={"gate_id": "delivery", "verdict": "PASS"}) as sg,
            ):
                res = srv.call_tool(
                    "approve_gate",
                    {
                        "run_dir": str(run_dir),
                        "gate_id": "delivery",
                        "verdict": Verdict.PASS.value,
                        "reason": "verified",
                    },
                )
                self.assertEqual(res["status"], "ok", res)
                cap.assert_called_once()
                self.assertEqual(sg.call_args.kwargs["current_profile"], {"profile": "v242"})

    def test_single_entry_run_pipeline_and_workflow_scripts(self) -> None:
        from unittest.mock import patch as mock_patch
        from omp_fluent_mcp.cli import main as cli_main
        from omp_fluent_mcp.cli_ops import handle_run_pipeline
        from scripts.check_all import _auto_workers
        from scripts.check_docs_drift import check_docs_drift
        from scripts.test_affected import find_affected_tests
        from tests._assessment_run import prepare_synthetic_project

        # 1. Static workflow automation scripts work cleanly.
        drift = check_docs_drift()
        self.assertEqual(drift["status"], "PASS", drift)
        direct = find_affected_tests([Path(__file__).resolve()], direct=True)
        self.assertIn("tests.test_wave2_autonomous_execution", direct)
        with mock_patch("psutil.virtual_memory") as vm:
            vm.return_value.available = 3.5 * 1e9
            self.assertLessEqual(_auto_workers(), 2)
            vm.return_value.available = 12.0 * 1e9
            self.assertGreaterEqual(_auto_workers(), 1)

        # 2. Single-entry `omp-fluent run` pipeline honors --until stages, stop-task, and lock-readonly.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            proj = prepare_synthetic_project(root, "01-mixing-elbow")
            checked = handle_run_pipeline(proj, until="check")
            self.assertEqual((checked["status"], checked["stage"]), ("ok", "check"))

            frozen = handle_run_pipeline(proj, run_id="pipe-01", until="freeze")
            self.assertEqual((frozen["status"], frozen["stage"]), ("ok", "freeze"))
            run_dir = Path(frozen["run_dir"])
            store = RunStore(run_dir)
            self.assertTrue(store.allows_write("solve"))
            self.assertTrue(store.allows_write(["mesh", "deliver"]))

            with (
                mock_patch("omp_fluent_mcp.cli_ops.handle_solve_submit", return_value={"status": "ok", "job": {"state": "queued"}}) as sub,
                mock_patch("omp_fluent_mcp.cli_ops.handle_solve_run", return_value={"command_outcome": {"met": True}}) as srun,
            ):
                delivered = handle_run_pipeline(run_dir, until="deliver")
                self.assertEqual((delivered["status"], delivered["stage"]), ("ok", "deliver"))
                self.assertEqual(delivered["stages"]["deliver"]["report_sync"]["status"], "ok")
                sub.assert_called_once()
                srun.assert_called_once()

            # Read-only lock blocks `omp-fluent run` cleanly.
            self.assertEqual(cli_main(["lock-readonly", str(run_dir), "--reason", "freeze-check"]), 0)
            self.assertFalse(store.allows_write("solve"))
            with self.assertRaisesRegex(RunStoreError, "read_only_locked"):
                handle_run_pipeline(run_dir, until="deliver")


if __name__ == "__main__":
    unittest.main()

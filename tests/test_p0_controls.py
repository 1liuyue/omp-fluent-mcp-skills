"""Live admission via a mock launcher and manual controls via the real Saga."""
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock, patch

from omp_platform.post.solve_evidence import verified_solution
from omp_platform.project import init_project_run
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.tx import compile_transaction_plan
from omp_platform.verdicts import Verdict
from pyfluent_mcp_compat.backends import FakeFluentBackend
from pyfluent_mcp_compat.backends.pyfluent_backend import PyFluentBackend
from pyfluent_mcp_compat.profile import _OPERATIONS
from pyfluent_mcp_compat.server import OmpMcpServer
from tests._demo_fixtures import prepare_synthetic_project


class LiveAdmission(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        project = prepare_synthetic_project(root, "01-mixing-elbow")
        self.args = {"run_dir": init_project_run(project, decision="admission")["run_dir"]}
        self.store = RunStore(self.args["run_dir"])
        self.launch = Mock()
        self.srv = OmpMcpServer(backend=PyFluentBackend(launcher=self.launch), allowed_roots=[root])
        self.addCleanup(self.srv.call_tool, "disconnect")
        self.budget = self.enterContext(patch("pyfluent_mcp_compat.handlers_frame.check_budget"))

    def grant(self, actions, scope="write-approved"):
        prop = self.store.propose_grant(scope=scope, allow_actions=actions)
        self.store.approve_grant_oob(nonce=prop["challenge_nonce"], grantor="fixture")

    def test_missing_revoked_or_wrong_grants_never_launch(self):
        def denied():
            result = self.srv.call_tool("connect", self.args)
            self.assertEqual(result.get("error_code"), "permission_denied", result)
            self.launch.assert_not_called()
        denied()
        self.grant(["mesh"])
        denied()
        self.store.revoke_active_grant()
        self.grant(["solve"], scope="read-only")
        denied()
        self.store.revoke_active_grant()
        self.grant(["solve"])
        self.store.revoke_active_grant()
        denied()

    def test_freeze_even_with_active_grant(self):
        self.grant(["solve"])
        tx, _ = self.store.begin_transaction(idempotency_key="test", layer="mesh",
                                             preview_sha256="preview", request={})
        for status in ("pending", "unknown-interrupted"):
            if status != "pending":
                self.store.finalize_transaction(tx_id=tx["tx_id"], status=status)
            result = self.srv.call_tool("connect", self.args)
            self.assertEqual(result.get("error_code"), "writes_frozen_interrupted", result)
            self.launch.assert_not_called()

    def test_failed_budget_check_prevents_launch(self):
        self.grant(["solve"])
        self.budget.side_effect = RunStoreError("insufficient_available_memory")
        result = self.srv.call_tool("connect", self.args)
        self.assertEqual(result["status"], "error", result)
        self.assertIn("insufficient_available_memory", result["message"])
        self.launch.assert_not_called()

    def test_authorized_control_checks_budget_and_requires_explicit_commit(self):
        self.grant(["solve"])
        self.assertEqual(self.srv.call_tool("connect", self.args)["status"], "ok")
        self.budget.assert_called_once()
        self.launch.assert_called_once()
        self.srv.call_tool("set_workflow_phase", dict(self.args, layer="solve"))
        matrix = dict(dimension=3, profile_status="matched_receipts", operations=[
            dict(operation=k, state="verified_live", available=True, values=values)
            for k, (_, _, values) in _OPERATIONS.items()])
        session = self.launch.return_value
        init = session.settings.solution.initialization.hybrid_initialize
        session.application_runtime.is_solution_data_available.return_value = True
        with patch("pyfluent_mcp_compat.handlers_solve.capability_matrix", return_value=matrix), \
                patch.object(self.srv.backend, "checkpoint", return_value="before"):
            preview = self.srv.call_tool("solve_control", dict(self.args, action="initialize"))
            self.assertEqual(preview["status"], "preview", preview)
            init.assert_not_called()
            request = dict(self.args, patch=preview["patch"], preview_sha256=preview["preview_sha256"],
                           idempotency_key="test")
            result = self.srv.call_tool("cfd_transaction", request)
            self.assertEqual(result["status"], "committed", result)
            init.assert_called_once()
            self.assertTrue(result["readback"]["solution_available"])


class ManualControls(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = RunStore(self.root)
        self.store.init_run(decision="manual control")
        prop = self.store.propose_grant(scope="write-approved", allow_actions=["solve"])
        self.store.approve_grant_oob(nonce=prop["challenge_nonce"], grantor="fixture")
        self.backend = FakeFluentBackend()
        self.server = OmpMcpServer(backend=self.backend, allowed_roots=[self.root])
        self.call("connect")
        self.call("set_workflow_phase", layer="solve")

    def call(self, tool, **kwargs):
        return self.server.call_tool(tool, {"run_dir": str(self.root), **kwargs})

    def request(self, action):
        before = self.backend.read_state()
        preview = self.call("solve_control", action=action)
        self.assertEqual(preview["status"], "preview", preview)
        self.assertEqual(self.backend.read_state(), before)
        return dict(patch=preview["patch"], preview_sha256=preview["preview_sha256"], idempotency_key=action)

    def test_initialize_idempotent_and_requires_readback(self):
        for action, method in (("initialize", "hybrid"), ("hybrid_initialize", "hybrid"),
                               ("standard_initialize", "standard")):
            req = self.request(action)
            stale = self.call("cfd_transaction", **dict(req, preview_sha256="stale"))
            self.assertEqual(stale["error_code"], "stale_preview")
            result = self.call("cfd_transaction", **req)
            self.assertEqual(result["status"], "committed", result)
            self.assertEqual(self.backend.state["initialized"], method)
            self.assertTrue(self.call("cfd_transaction", **req)["duplicate"])
        transactions = self.store.list_transactions()
        self.assertEqual(len(transactions), 3)
        for tx in transactions:
            self.assertTrue(tx["checkpoint_ref"])
            self.assertIs(json.loads(tx["readback_json"])["solution_available"], True)
        gate = next(g for g in self.store.list_gates() if g["gate_id"] == "solve_integrity")
        self.assertEqual(gate["verdict"], Verdict.UNKNOWN.value)

    def test_rollback_or_freeze_on_readback_failure(self):
        baseline = self.backend.read_state()
        self.backend.fail_readback = True
        result = self.call("cfd_transaction", **self.request("standard_initialize"))
        self.assertEqual(result["status"], "rolled_back", result)
        self.assertEqual(self.backend.read_state(), baseline)
        self.backend.fail_rollback = True
        result = self.call("cfd_transaction", **self.request("hybrid_initialize"))
        self.assertEqual(result["status"], "unknown-interrupted", result)
        self.assertEqual(self.call("solve_control", action="initialize")["error_code"], "writes_frozen_interrupted")

    def test_disconnect_after_initialize_freezes_and_reconciliation_does_not_prove_solve(self):
        request = self.request("initialize")
        result = self.call("cfd_transaction", **request, simulate_crash_after_apply=True)
        self.assertEqual(self.backend.state["initialized"], "hybrid")
        self.assertEqual(result["status"], "unknown-interrupted", result)
        self.assertTrue(self.store.list_transactions()[-1]["checkpoint_ref"])
        self.assertEqual(self.call("solve_control", action="save_reload")["error_code"], "writes_frozen_interrupted")
        self.store.recover_transaction(tx_id=result["tx_id"], resolution="reconciled", operator="fixture")
        gate = next(g for g in self.store.list_gates() if g["gate_id"] == "solve_integrity")
        self.assertEqual(gate["verdict"], Verdict.UNKNOWN.value)

    def test_snapshot_registration_interruption_preserves_verified_final(self):
        snapshot = self.root / "input/spec-snapshot.json"
        snapshot.parent.mkdir(parents=True, exist_ok=True)
        snapshot.write_text(json.dumps(dict(spec_sha256="fixture", spec={"source": {"sha256": "source"}})))
        self.store.anchor_spec_snapshot(spec_sha256="fixture", snapshot_file_sha256=sha256_file(snapshot))
        final = self.root / "solve/final"
        case, data = self.backend.save_case_data(final)
        receipt = final / "reload-receipt.json"
        receipt.write_text(json.dumps(dict(cas_sha256=sha256_file(case), dat_sha256=sha256_file(data),
                                           finite_ok=True, reloaded=True, final_verified=True, stages=[{}])))
        for path, role in ((case, "final_case"), (data, "final_data"), (receipt, "reload_receipt")):
            self.store.register_artifact(path=path, role=role, producer="cfd_transaction")
        tx, _ = self.store.begin_transaction(idempotency_key="prior", layer="solve", preview_sha256="prior",
                                             request={"patch": {"solve_spec": True}})
        self.store.finalize_transaction(tx_id=tx["tx_id"], status="committed",
                                        readback=dict(source_sha256="source", final_verified=True, stages_verified=1))
        old = verified_solution(self.store, verify_fields=True)
        artifacts = self.store.list_artifacts()
        conn = sqlite3.connect(self.store.db_path)
        try:
            conn.execute("""CREATE TRIGGER reject_second_file BEFORE INSERT ON artifacts
                            WHEN NEW.role = 'snapshot_data' BEGIN SELECT RAISE(ABORT, 'fixture'); END""")
        finally:
            conn.close()
        result = self.call("cfd_transaction", **self.request("save_reload"))
        self.assertEqual(result["status"], "rolled_back", result)
        self.assertIn("fixture", result["error"])
        self.assertEqual(self.store.list_artifacts(), artifacts)
        self.assertEqual(verified_solution(self.store, verify_fields=True), old)

    def test_snapshot_never_replaces_final_and_requires_verified_reload(self):
        final = self.root / "solve/final/final.cas.h5"
        final.parent.mkdir(parents=True, exist_ok=True)
        final.write_bytes(b"prior")
        req = self.request("save_reload")
        self.assertFalse((self.root / "solve/snapshots").exists())
        with patch.object(self.backend, "reload_case_data", return_value={"reloaded": True, "finite_ok": False}):
            result = self.call("cfd_transaction", **req)
        self.assertEqual(result["status"], "rolled_back", result)
        self.assertFalse(self.store.list_artifacts())
        result = self.call("cfd_transaction", **dict(req, idempotency_key="retry"))
        self.assertEqual(result["status"], "committed", result)
        self.assertTrue(result["readback"]["reloaded"]["finite_ok"])
        self.assertEqual(final.read_bytes(), b"prior")
        artifacts = self.store.list_artifacts()
        self.assertEqual(len(artifacts), 3)
        for row in artifacts:
            self.assertTrue(row["rel_path"].startswith("solve/snapshots/" + result["tx_id"] + "/"))
            self.assertEqual(row["producer"], "cfd_transaction")
        self.assertTrue(self.call("cfd_transaction", **dict(req, idempotency_key="retry"))["duplicate"])

    def test_exclusive_actions_and_frozen_initialization(self):
        for bad in ({"initialize":"unknown"}, {"save_reload":1}, {"initialize":"hybrid", "iterations":2},
                    {"initialize":"standard", "save_reload":True}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compile_transaction_plan({}, bad)
        with self.assertRaises(ValueError):
            compile_transaction_plan({"solution":{"initialization":"resume"}}, {"initialize":"hybrid"})

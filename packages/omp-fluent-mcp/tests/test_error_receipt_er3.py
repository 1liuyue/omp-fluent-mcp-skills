"""ER-3: run-bound Error Receipt persistence and ephemeral semantics.

These are public-interface checks over the real in-process MCP servers, the
Evidence Store and the shared tool-identity seam:

* a run-bound failure is committed through ``RunArtifactStore.commit_receipt``
  with a stable ID, a versioned locator and manifest/outputs registration;
* a failure with no run is explicitly ephemeral and never enters formal run
  evidence or the Run Index;
* repeated identical failures keep the original receipt while a reused explicit
  receipt ID with different content returns a structured integrity failure;
* transaction/recovery payloads and sanitization survive persistence;
* formal receipts survive scratch cleanup.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (ROOT, SCRIPTS, SRC):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.artifact_views import list_artifacts  # noqa: E402
from omp_platform.evidence_io import RunArtifactStore  # noqa: E402
from omp_platform.permission_grant import create_grant  # noqa: E402
from omp_platform.run_index import rebuild_run_index  # noqa: E402
from scripts.audit_runs import clean_scratch  # noqa: E402

from pyfluent_mcp_compat import tool_registry  # noqa: E402
from pyfluent_mcp_compat.error_receipt import (  # noqa: E402
    DIAGNOSTIC_LIMIT,
    error_envelope,
    persist_error_receipt,
    recovery_directive,
    run_context,
)
from pyfluent_mcp_compat.server import CompatSolveMCP  # noqa: E402
from pyfluent_mcp_compat.toolkit_server import create_toolkit_server  # noqa: E402
from pyfluent_mcp_compat.tool_transaction import apply_cfd_transaction_tool  # noqa: E402


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _init_run(base: Path, name: str = "run") -> Path:
    run_dir = base / name
    init_run(run_dir, mode="post-only", decision="error receipt persistence")
    return run_dir


class _RollbackBackend:
    """Fake backend that forces one bounded, proven transaction rollback."""

    async def validate_code(self, code: str) -> dict:
        return {"valid": True}

    async def resilient_control(self, *, action: str, name: str | None = None) -> dict:
        if action == "checkpoint":
            return {
                "status": "ok",
                "checkpoint": {
                    "name": name,
                    "path": f".evidence/checkpoints/{name}.cas.h5",
                    "include_data": True,
                    "journal_seq": 1,
                },
            }
        if action == "rollback":
            return {
                "status": "ok",
                "rollback": True,
                "restored": True,
                "checkpoint": {
                    "name": name,
                    "path": f".evidence/checkpoints/{name}.cas.h5",
                },
            }
        return {"status": "ok"}

    async def run_code(self, code: str) -> dict:
        return {"status": "error", "stderr": "injected execution failure"}

    def _actual_iteration(self):
        return (17,)


class FormalReceiptWireTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = _init_run(self.base)
        self.server = CompatSolveMCP()

    async def _missing_transcript_call(self) -> dict:
        return _payload(
            await self.server.call_tool(
                "evaluate_recovery",
                {
                    "run_dir": str(self.run_dir),
                    "transcript_path": str(self.base / "missing.trn"),
                },
            )
        )

    async def test_run_bound_error_has_locator_manifest_and_version(self) -> None:
        payload = await self._missing_transcript_call()
        self.assertEqual(payload["status"], "error")
        self.assertFalse(payload["ephemeral"])
        receipt_id = payload["receipt_id"]
        expected = f".evidence/v1/receipts/{receipt_id}.json"
        self.assertEqual(payload["receipt"], expected)
        physical = self.run_dir / expected
        self.assertTrue(physical.is_file())

        body = _load_json(physical)
        self.assertEqual(body["receipt_id"], receipt_id)
        self.assertEqual(body["tool"], "evaluate_recovery")
        self.assertEqual(body["route"], tool_registry.COMPAT_ROUTE)
        self.assertEqual(body["error_code"], "input_missing")
        self.assertFalse(body["ephemeral"])

        manifest = _load_json(self.run_dir / ".evidence" / "manifest.json")
        entry = manifest["artifacts"][receipt_id]
        self.assertEqual(entry["kind"], "receipt")
        self.assertEqual(entry["path"], expected)
        self.assertEqual(entry["result_version"], "v1")
        self.assertEqual(entry["producer"], "evaluate_recovery")
        self.assertEqual(
            entry["sha256"], hashlib.sha256(physical.read_bytes()).hexdigest()
        )

        outputs = _load_json(self.run_dir / ".evidence" / "outputs.json")["outputs"]
        matching = [item for item in outputs if item["path"] == expected]
        self.assertEqual(len(matching), 1)

        listed = list_artifacts(self.run_dir, step="error", kind="receipt")
        self.assertIn(
            receipt_id, {row["id"] for row in listed["artifacts"]}
        )

    async def test_duplicate_error_keeps_original_receipt(self) -> None:
        first = await self._missing_transcript_call()
        physical = self.run_dir / first["receipt"]
        original_bytes = physical.read_bytes()
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")
        outputs_before = _load_json(self.run_dir / ".evidence" / "outputs.json")

        second = await self._missing_transcript_call()
        self.assertEqual(second["receipt_id"], first["receipt_id"])
        self.assertEqual(second["receipt"], first["receipt"])
        self.assertFalse(second["ephemeral"])
        self.assertEqual(physical.read_bytes(), original_bytes)
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json"), manifest_before
        )
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "outputs.json"), outputs_before
        )

    async def test_new_result_version_receives_its_own_receipt(self) -> None:
        first = await self._missing_transcript_call()
        store = RunArtifactStore(self.run_dir)
        store.layout.create_version("v2")
        store.layout.write_current("v2", signoff_status="pending-signoff")

        transcript = self.base / "run.trn"
        transcript.write_text("iter continuity\n100 1e-4\n", encoding="utf-8")
        payload = _payload(
            await self.server.call_tool(
                "evaluate_recovery",
                {
                    "run_dir": str(self.run_dir),
                    "transcript_path": str(transcript),
                    "max_attempts": 99,
                },
            )
        )
        self.assertEqual(payload["error_code"], "invalid_arguments")
        self.assertFalse(payload["ephemeral"])
        self.assertNotEqual(payload["receipt_id"], first["receipt_id"])
        self.assertTrue(
            payload["receipt"].startswith(".evidence/v2/receipts/"), payload["receipt"]
        )
        manifest = _load_json(self.run_dir / ".evidence" / "manifest.json")
        self.assertEqual(
            manifest["artifacts"][payload["receipt_id"]]["result_version"], "v2"
        )

    async def test_toolkit_dispatcher_nested_run_dir_persists_formally(self) -> None:
        toolkit = create_toolkit_server()
        payload = _payload(
            await toolkit.call_tool(
                "cfd_audit_run",
                {
                    "action": "validate_vs_field",
                    "params": {
                        "measured_csv": str(self.base / "measured.csv"),
                        "cfd_csv": str(self.base / "cfd.csv"),
                        "measured_col": "value",
                        "run_dir": str(self.run_dir),
                    },
                },
            )
        )
        self.assertEqual(payload["route"], tool_registry.TOOLKIT_ROUTE)
        self.assertEqual(payload["error_class"], "precondition")
        self.assertFalse(payload["ephemeral"])
        self.assertTrue((self.run_dir / payload["receipt"]).is_file())
        manifest = _load_json(self.run_dir / ".evidence" / "manifest.json")
        self.assertIn(payload["receipt_id"], manifest["artifacts"])

    async def test_invalid_run_directory_reports_write_failure(self) -> None:
        ephemeral_dir = self.base / "ephemeral"
        missing_run = self.base / "not-a-run"
        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(ephemeral_dir)}):
            payload = _payload(
                await self.server.call_tool(
                    "evaluate_recovery",
                    {
                        "run_dir": str(missing_run),
                        "transcript_path": str(self.base / "missing.trn"),
                    },
                )
            )
        self.assertEqual(payload["error_code"], "receipt_write_failed")
        self.assertEqual(payload["error_class"], "integrity")
        self.assertEqual(payload["recovery"]["kind"], "escalate_human")
        self.assertTrue(payload["ephemeral"])
        self.assertIsNone(payload["receipt"])
        original = payload["details"]["original_error"]
        self.assertEqual(original["error_code"], "input_missing")
        self.assertIn("transcript not found", original["message"])
        diagnostic = Path(payload["details"]["diagnostic_receipt"])
        self.assertTrue(payload["details"]["diagnostic_ephemeral"])
        self.assertTrue(diagnostic.is_relative_to(ephemeral_dir))
        body = _load_json(diagnostic)
        self.assertTrue(body["ephemeral"])
        self.assertEqual(body["error_code"], "input_missing")
        self.assertFalse(missing_run.exists())

    async def test_legacy_run_reports_write_failure(self) -> None:
        legacy = self.base / "legacy"
        legacy.mkdir()
        (legacy / "run.json").write_text("{}", encoding="utf-8")
        ephemeral_dir = self.base / "ephemeral"
        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(ephemeral_dir)}):
            payload = _payload(
                await self.server.call_tool(
                    "evaluate_recovery",
                    {
                        "run_dir": str(legacy),
                        "transcript_path": str(self.base / "missing.trn"),
                    },
                )
            )
        self.assertEqual(payload["error_code"], "receipt_write_failed")
        self.assertEqual(payload["error_class"], "integrity")
        self.assertEqual(payload["recovery"]["kind"], "escalate_human")
        self.assertIsNone(payload["receipt"])
        self.assertEqual(
            payload["details"]["original_error"]["error_code"], "input_missing"
        )
        self.assertFalse((legacy / ".evidence").exists())
        self.assertEqual(
            sorted(path.name for path in legacy.iterdir()), ["run.json"]
        )

    async def test_corrupt_outputs_index_reports_write_failure(self) -> None:
        outputs = self.run_dir / ".evidence" / "outputs.json"
        corrupt = b"{not json"
        outputs.write_bytes(corrupt)
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")
        ephemeral_dir = self.base / "ephemeral"
        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(ephemeral_dir)}):
            payload = _payload(
                await self.server.call_tool(
                    "evaluate_recovery",
                    {
                        "run_dir": str(self.run_dir),
                        "transcript_path": str(self.base / "missing.trn"),
                    },
                )
            )
        self.assertEqual(payload["error_code"], "receipt_write_failed")
        self.assertEqual(payload["error_class"], "integrity")
        self.assertEqual(payload["recovery"]["kind"], "escalate_human")
        self.assertTrue(payload["ephemeral"])
        self.assertIsNone(payload["receipt"])
        self.assertIsNone(payload.get("receipt_id"))
        self.assertEqual(
            payload["details"]["original_error"]["error_code"], "input_missing"
        )
        self.assertEqual(outputs.read_bytes(), corrupt)
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json"), manifest_before
        )
        diagnostic = Path(payload["details"]["diagnostic_receipt"])
        self.assertTrue(payload["details"]["diagnostic_ephemeral"])
        self.assertTrue(diagnostic.is_relative_to(ephemeral_dir))
        self.assertEqual(_load_json(diagnostic)["error_code"], "input_missing")


class EphemeralExclusionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.runs_dir = self.base / "runs"
        self.runs_dir.mkdir()
        self.run_dir = _init_run(self.runs_dir, "case80-check-1214-1200")
        self.ephemeral_dir = self.base / "ephemeral"

    def test_envelope_without_receipt_is_explicitly_ephemeral(self) -> None:
        payload = error_envelope(
            error_code="probe_failed",
            message="probe failed",
            error_class="probe",
            recovery=recovery_directive("retry", retryable=True),
        )
        self.assertIsNone(payload["receipt"])
        self.assertTrue(payload["ephemeral"])

    async def test_solve_and_toolkit_errors_without_run_stay_out_of_formal_evidence(self) -> None:
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")
        outputs_before = _load_json(self.run_dir / ".evidence" / "outputs.json")
        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(self.ephemeral_dir)}):
            solve = _payload(
                await CompatSolveMCP().call_tool(
                    "set_workflow_phase", {"phase": "bogus"}
                )
            )
            toolkit = _payload(
                await create_toolkit_server().call_tool(
                    "cfd_preflight", {"action": "bogus", "params": {}}
                )
            )
        for label, payload in (("solve", solve), ("toolkit", toolkit)):
            with self.subTest(server=label):
                self.assertTrue(payload["ephemeral"])
                target = Path(payload["receipt"])
                self.assertTrue(target.is_relative_to(self.ephemeral_dir))
                self.assertTrue(target.is_file())
                body = _load_json(target)
                self.assertTrue(body["ephemeral"])
                self.assertEqual(body["receipt_id"], payload["receipt_id"])
        self.assertNotEqual(solve["receipt_id"], toolkit["receipt_id"])
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json"), manifest_before
        )
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "outputs.json"), outputs_before
        )

        index = rebuild_run_index(self.runs_dir)
        index_text = index.read_text(encoding="utf-8")
        self.assertIn(self.run_dir.name, index_text)
        self.assertNotIn(solve["receipt_id"], index_text)
        self.assertNotIn(toolkit["receipt_id"], index_text)

    async def test_formal_receipt_survives_scratch_cleanup(self) -> None:
        formal = _payload(
            await CompatSolveMCP().call_tool(
                "evaluate_recovery",
                {
                    "run_dir": str(self.run_dir),
                    "transcript_path": str(self.base / "missing.trn"),
                },
            )
        )
        self.assertFalse(formal["ephemeral"])
        receipt_file = self.run_dir / formal["receipt"]
        formal_bytes = receipt_file.read_bytes()
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")

        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(self.ephemeral_dir)}):
            ephemeral = _payload(
                await create_toolkit_server().call_tool(
                    "cfd_preflight", {"action": "bogus", "params": {}}
                )
            )
        self.assertTrue(ephemeral["ephemeral"])

        scratch = self.runs_dir / "_scratch" / "demo"
        scratch.mkdir(parents=True)
        (scratch / "temp.txt").write_text("temporary", encoding="utf-8")
        report = clean_scratch(self.base, apply=True)
        self.assertEqual(report["status"], "ok")
        self.assertFalse(scratch.exists())
        self.assertEqual(receipt_file.read_bytes(), formal_bytes)
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json"), manifest_before
        )

        shutil.rmtree(self.ephemeral_dir)
        self.assertFalse(self.ephemeral_dir.exists())
        replay = _payload(
            await CompatSolveMCP().call_tool(
                "evaluate_recovery",
                {
                    "run_dir": str(self.run_dir),
                    "transcript_path": str(self.base / "missing.trn"),
                },
            )
        )
        self.assertEqual(replay["receipt_id"], formal["receipt_id"])
        self.assertEqual(receipt_file.read_bytes(), formal_bytes)


class DuplicateAndConflictTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = _init_run(self.base)

    def _envelope(self, message: str, **projection) -> dict:
        return error_envelope(
            error_code="producer_failure",
            message=message,
            error_class="integrity",
            recovery=recovery_directive("retry", retryable=True),
            tool="producer",
            route=tool_registry.COMPAT_ROUTE,
            **projection,
        )

    def test_reused_receipt_id_with_different_content_is_an_integrity_error(self) -> None:
        first = persist_error_receipt(
            self._envelope("first failure"),
            run_dir=str(self.run_dir),
            receipt_id="stable-error-receipt",
        )
        self.assertEqual(first["receipt_id"], "stable-error-receipt")
        self.assertFalse(first["ephemeral"])
        physical = self.run_dir / first["receipt"]
        original_bytes = physical.read_bytes()
        manifest_before = _load_json(self.run_dir / ".evidence" / "manifest.json")

        conflict = persist_error_receipt(
            self._envelope("second failure"),
            run_dir=str(self.run_dir),
            receipt_id="stable-error-receipt",
        )
        self.assertEqual(conflict["status"], "error")
        self.assertEqual(conflict["error_code"], "receipt_conflict")
        self.assertEqual(conflict["error_class"], "integrity")
        self.assertEqual(conflict["recovery"]["kind"], "escalate_human")
        self.assertEqual(conflict["details"]["receipt_id"], "stable-error-receipt")
        self.assertEqual(conflict["details"]["existing_path"], first["receipt"])
        self.assertEqual(
            conflict["details"]["original_error"]["error_code"], "producer_failure"
        )
        self.assertEqual(physical.read_bytes(), original_bytes)
        self.assertEqual(
            _load_json(self.run_dir / ".evidence" / "manifest.json"), manifest_before
        )

    async def test_identity_seam_duplicate_keeps_original_and_conflict_is_structured(self) -> None:
        calls = {"count": 0}

        async def handler(run_dir: str | None = None) -> dict:
            calls["count"] += 1
            message = "same failure" if calls["count"] <= 2 else "changed failure"
            return self._envelope(message, receipt_id="seam-receipt")

        wrapped = tool_registry.with_tool_identity(
            handler, tool="seam_tool", route=tool_registry.COMPAT_ROUTE
        )
        first = await wrapped(run_dir=str(self.run_dir))
        physical = self.run_dir / first["receipt"]
        original_bytes = physical.read_bytes()

        duplicate = await wrapped(run_dir=str(self.run_dir))
        self.assertEqual(duplicate["receipt_id"], first["receipt_id"])
        self.assertEqual(duplicate["receipt"], first["receipt"])
        self.assertEqual(physical.read_bytes(), original_bytes)

        # A third call changes content under the same explicit ID: evidence is
        # never overwritten; the caller gets a structured integrity failure.
        conflict = await wrapped(run_dir=str(self.run_dir))
        self.assertEqual(conflict["error_code"], "receipt_conflict")
        self.assertEqual(conflict["error_class"], "integrity")
        self.assertEqual(conflict["details"]["receipt_id"], "seam-receipt")
        self.assertEqual(physical.read_bytes(), original_bytes)


class PayloadPreservationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = _init_run(self.base)
        self.ephemeral_dir = self.base / "ephemeral"

    async def test_transaction_failure_keeps_status_checkpoint_and_rollback_proof(self) -> None:
        create_grant(self.run_dir, grantor="er3-test-human", scope="write-approved")
        server = CompatSolveMCP(backends={"pyfluent": _RollbackBackend()})
        with patch.dict(os.environ, {"OMP_EPHEMERAL_RECEIPT_DIR": str(self.ephemeral_dir)}):
            payload = _payload(
                await server.call_tool(
                    "apply_cfd_transaction",
                    {
                        "run_dir": str(self.run_dir),
                        "step_id": "validate_setup",
                        "capability": "fluent-write",
                        "patch_code": "session.settings",
                        "idempotency_key": "er3-transaction",
                        "verification_probe": {"monitor_sets": ["residual"]},
                    },
                )
            )
        self.assertEqual(payload["error_code"], "transaction_rolled_back")
        self.assertEqual(payload["transaction_status"], "rolled_back")
        self.assertFalse(payload["ephemeral"])
        body = _load_json(Path(self.run_dir) / str(payload["receipt"]))
        self.assertEqual(body["transaction_status"], "rolled_back")
        self.assertEqual(body["transaction_id"], payload["transaction_id"])
        self.assertEqual(body["checkpoint"], payload["checkpoint"])
        self.assertEqual(body["rollback"], payload["rollback_proof"])
        self.assertTrue(body["rollback"]["ok"])
        self.assertEqual(body["before_iteration"], 17)
        self.assertEqual(body["execution"]["status"], "error")

    def test_recovery_state_payload_survives_formal_persistence(self) -> None:
        envelope = error_envelope(
            error_code="recovery_failed",
            message="recovery state transition failed",
            error_class="internal",
            recovery=recovery_directive("escalate_human"),
            tool="evaluate_recovery",
            route=tool_registry.COMPAT_ROUTE,
            state="ROLLBACK_AND_TUNE",
            reason="bounded_single_variable_trial",
            attempts_used=2,
            human_review_required=True,
            checkpoint="cp-0007",
        )
        persisted = persist_error_receipt(envelope, run_dir=str(self.run_dir))
        body = _load_json(self.run_dir / persisted["receipt"])
        self.assertEqual(body["state"], "ROLLBACK_AND_TUNE")
        self.assertEqual(body["reason"], "bounded_single_variable_trial")
        self.assertEqual(body["attempts_used"], 2)
        self.assertTrue(body["human_review_required"])
        self.assertEqual(body["checkpoint"], "cp-0007")

    def test_persisted_receipt_keeps_sanitized_message_and_bounded_diagnostics(self) -> None:
        envelope = error_envelope(
            error_code="probe_failed",
            message=(
                "failed at C:\\Users\\alice\\case.cas.h5 "
                "ANSYSLMD_LICENSE_FILE=1055@license-host"
            ),
            error_class="probe",
            recovery=recovery_directive("retry", retryable=True),
            tool="probe",
            route=tool_registry.COMPAT_ROUTE,
            details={"stderr": "E:\\secret\\solver.log\n" + ("x" * 4000)},
        )
        persisted = persist_error_receipt(envelope, run_dir=str(self.run_dir))
        body = _load_json(self.run_dir / persisted["receipt"])
        self.assertNotIn("alice", body["message"])
        self.assertNotIn("1055@", body["message"])
        self.assertNotIn("ANSYSLMD", body["message"])
        self.assertLessEqual(
            len(body["details"]["diagnostic"]["stderr"]), DIAGNOSTIC_LIMIT
        )


class RunContextTests(unittest.TestCase):
    def test_receipt_run_dir_wins_over_run_dir(self) -> None:
        self.assertEqual(
            run_context({"run_dir": "run", "receipt_run_dir": "receipts"}),
            "receipts",
        )
        self.assertEqual(run_context({"run_dir": "run"}), "run")
        self.assertEqual(
            run_context({"action": "audit", "params": {"run_dir": "nested"}}),
            "nested",
        )
        self.assertIsNone(run_context({"runs_dir": "runs"}))
        self.assertIsNone(run_context({"run_dir": ""}))


if __name__ == "__main__":
    unittest.main()

"""AT-2: ``apply_cfd_transaction`` rides the one Approved Transaction lifecycle.

These are real ``tools/call`` regressions over a temporary Evidence Store run and
fake backends: no Fluent session or license is required. They cover validation,
checkpoint failure, readback mismatch, verification rollback, rollback failure,
snapshot-only disclosure, idempotency replay/conflict and contention.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
SCRIPTS = SRC
for _path in (ROOT, SCRIPTS, SRC):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.permission_grant import create_grant  # noqa: E402

from pyfluent_mcp_compat.server import CompatSolveMCP  # noqa: E402


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


class _FakeBackend:
    """Minimal PyFluent backend surface used by the transaction adapter."""

    def __init__(
        self,
        *,
        validation: str = "ok",
        checkpoint: str = "ok",
        rollback: str = "ok",
        execution: str = "ok",
        stale_readback: bool = False,
        monitors: dict | None = None,
        resilient: bool = True,
        snapshot: bool = False,
        iteration: int = 10,
    ) -> None:
        self.validation = validation
        self.checkpoint = checkpoint
        self.rollback = rollback
        self.execution = execution
        self.stale_readback = stale_readback
        self.monitors = monitors
        self.iteration = iteration
        self.state = {"solution.methods": "old"}
        self.run_codes: list[str] = []
        self.checkpoint_calls = 0
        self.rollback_calls = 0
        self.snapshot_calls = 0
        self.snapshot_apply_calls = 0
        self.entered: asyncio.Event | None = None
        self.gate: asyncio.Event | None = None
        if not resilient:
            self.resilient_control = None
        if not snapshot:
            self.capture_snapshot = None
            self.apply_snapshot = None

    def _actual_iteration(self) -> tuple[int]:
        return (self.iteration,)

    async def validate_code(self, code: str) -> dict:
        if self.validation != "ok":
            return {"valid": False, "message": "forbidden import"}
        return {"valid": True, "status": "ok"}

    async def resilient_control(self, *, action: str, name: str | None = None) -> dict:
        if action == "checkpoint":
            self.checkpoint_calls += 1
            if self.checkpoint != "ok":
                return {"status": "error", "message": "checkpoint store unavailable"}
            return {
                "status": "ok",
                "action": "checkpoint",
                "checkpoint": {
                    "name": name,
                    "path": f".evidence/checkpoints/{name}.cas.h5",
                    "include_data": True,
                    "journal_seq": 1,
                },
            }
        if action == "rollback":
            self.rollback_calls += 1
            if self.rollback != "ok":
                return {"status": "error", "message": "checkpoint restore failed"}
            return {
                "status": "ok",
                "action": "rollback",
                "checkpoint": {
                    "name": name,
                    "path": f".evidence/checkpoints/{name}.cas.h5",
                },
            }
        return {"status": "ok"}

    async def capture_snapshot(self, *, out_file: str, overwrite: bool = False) -> dict:
        self.snapshot_calls += 1
        path = Path(out_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"snapshot")
        return {
            "status": "ok",
            "action": "capture",
            "out_file": str(path),
            "sha256": "snapshot-sha",
            "size": 8,
        }

    async def apply_snapshot(self, *, case_file: str, include_mesh: bool = True) -> dict:
        self.snapshot_apply_calls += 1
        self.state["solution.methods"] = "old"
        return {"status": "ok", "applied": True, "case_file": case_file}

    async def run_code(self, code: str) -> dict:
        self.run_codes.append(code)
        if "iterate(" in code:
            self.iteration += 5
            return {"status": "ok", "stdout": "iterated", "stderr": ""}
        if self.entered is not None:
            self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.execution != "ok":
            return {"status": "error", "stdout": "", "stderr": "injected execution failure"}
        self.iteration += 1
        if not self.stale_readback:
            self.state["solution.methods"] = "new"
        return {"status": "ok", "stdout": "applied", "stderr": ""}

    async def get_state(self, paths: list[str] | None = None) -> dict:
        return {path: self.state.get(path) for path in (paths or [])}

    async def get_monitors(self, *, monitor_sets: list[str] | None = None) -> dict:
        if self.monitors is not None:
            return self.monitors
        return {
            "status": "ok",
            "monitor_sets": {
                "residual": {
                    "series": {"continuity": [1e-3, 8e-4, 6e-4, 4e-4, 2e-4, 1e-4]}
                }
            },
        }


def _healthy_monitors() -> dict:
    return _FakeBackend().monitors or {
        "status": "ok",
        "monitor_sets": {
            "residual": {
                "series": {"continuity": [1e-3, 8e-4, 6e-4, 4e-4, 2e-4, 1e-4]}
            }
        },
    }


def _live_shape_monitors() -> dict:
    return {
        "status": "ok",
        "monitor_sets": ["residual"],
        "results": {
            "residual": {
                "points": 6,
                "series": {
                    "continuity": {
                        "values": [1e-3, 8e-4, 6e-4, 4e-4, 2e-4, 1e-4],
                        "last": 1e-4,
                    }
                },
            }
        },
    }


def _nan_monitors() -> dict:
    return {
        "status": "ok",
        "monitor_sets": {
            "residual": {"tail": [1e-3, float("nan")], "non_finite_count": 1}
        },
    }


def _diverging_monitors() -> dict:
    return {
        "status": "ok",
        "monitor_sets": {
            "residual": {
                "series": {
                    "continuity": [1e-4, 5e-4, 2e-3, 1e-2, 5e-2, 2e-1, 1.0, 5.0, 20.0, 100.0]
                }
            }
        },
    }


class TransactionWireTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.run_dir = self.base / "run"
        init_run(
            self.run_dir,
            mode="post-only",
            decision="AT-2 Approved Transaction MCP wire test",
        )
        create_grant(
            self.run_dir,
            grantor="at2-test-human",
            scope="write-approved",
        )

    def _args(self, **overrides) -> dict:
        args = {
            "run_dir": str(self.run_dir),
            "step_id": "validate_setup",
            "capability": "fluent-write",
            "patch_code": "session.settings.solution.methods = 'new'",
            "idempotency_key": "at2-key-1",
            "expected_readback": {"solution.methods": "new"},
        }
        args.update(overrides)
        return args

    async def _call(self, backend: _FakeBackend, **overrides) -> dict:
        server = CompatSolveMCP(backends={"pyfluent": backend})
        result = await server.call_tool(
            "apply_cfd_transaction", self._args(**overrides)
        )
        return _payload(result)

    def _receipt(self, payload: dict) -> dict:
        return json.loads(
            (self.run_dir / str(payload["receipt"])).read_text(encoding="utf-8")
        )

    async def test_missing_required_fields_fail_closed(self):
        backend = _FakeBackend()
        payload = await self._call(
            backend,
            run_dir=None,
            step_id=None,
            capability=None,
            idempotency_key=None,
        )
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["error_code"], "invalid_arguments")
        self.assertEqual(payload["transaction_status"], "aborted_validation")
        missing = set(payload["missing_required_fields"])
        self.assertTrue(
            {"run_dir", "step_id", "capability", "idempotency_key"} <= missing
        )
        self.assertEqual(backend.run_codes, [])
        self.assertEqual(backend.checkpoint_calls, 0)

        no_evidence = await self._call(backend, expected_readback=None)
        self.assertEqual(no_evidence["error_code"], "invalid_arguments")
        self.assertIn(
            "expected_readback|verification_probe",
            no_evidence["missing_required_fields"],
        )

    async def test_standard_policy_auto_initializes_truthful_light_evidence(self):
        backend = _FakeBackend()
        new_run = self.base / "standard-light-run"
        new_run.mkdir()
        server = CompatSolveMCP(policy="standard", tool_profile="core", backends={"pyfluent": backend})
        result = await server.call_tool(
            "apply_cfd_transaction",
            {
                "run_dir": str(new_run),
                "idempotency_key": "std-light-key-1",
                "patch_code": "session.settings.solution.methods = 'new'",
                "expected_readback": {"solution.methods": "new"},
                "reason": "daily setup tweak",
            },
        )
        payload = _payload(result)
        self.assertNotEqual(payload.get("status"), "error", payload)
        run_json = json.loads((new_run / ".evidence" / "run.json").read_text(encoding="utf-8"))
        self.assertEqual(run_json["policy_mode"], "standard")
        gate_verdicts = json.loads((new_run / ".evidence" / "gates.json").read_text(encoding="utf-8"))["gates"]
        self.assertTrue(gate_verdicts)
        self.assertEqual({gate["verdict"] for gate in gate_verdicts}, {"UNKNOWN"})
        receipt = json.loads((new_run / str(payload["receipt"])).read_text(encoding="utf-8"))
        self.assertEqual(receipt["policy_mode"], "standard")
        self.assertEqual(receipt["verdict"], "EVIDENCE-COMPLETE")

    async def test_revision_guard_rejects_stale_request_without_side_effects(self):
        backend = _FakeBackend()
        revision_run = self.base / "revision-run"
        revision_run.mkdir()
        server = CompatSolveMCP(
            policy="standard", tool_profile="core", backends={"pyfluent": backend}
        )

        def args(key: str, revision: int | None = None) -> dict:
            payload = {
                "run_dir": str(revision_run),
                "idempotency_key": key,
                "patch_code": "session.settings.solution.methods = 'new'",
                "expected_readback": {"solution.methods": "new"},
                "revision": revision,
            }
            return payload

        first = _payload(
            await server.call_tool("apply_cfd_transaction", args("rev-1", 0))
        )
        self.assertEqual(first["status"], "ok", first)
        run_doc = json.loads(
            (revision_run / ".evidence" / "run.json").read_text(encoding="utf-8")
        )
        self.assertEqual(run_doc["transaction_revision"], 1)
        first_receipt = json.loads(
            (revision_run / str(first["receipt"])).read_text(encoding="utf-8")
        )
        self.assertEqual(first_receipt["revision"], 1)
        self.assertEqual(first_receipt["previous_revision"], 0)
        run_codes_before = list(backend.run_codes)
        checkpoints_before = backend.checkpoint_calls

        stale = _payload(
            await server.call_tool("apply_cfd_transaction", args("rev-stale", 0))
        )
        self.assertEqual(stale["status"], "error")
        self.assertEqual(stale["error_code"], "revision_conflict")
        self.assertEqual(stale["details"]["expected_revision"], 0)
        self.assertEqual(stale["details"]["current_revision"], 1)
        self.assertEqual(stale["repair"]["fields"], ["revision"])
        self.assertEqual(stale["repair"]["current_revision"], 1)
        self.assertEqual(backend.run_codes, run_codes_before)
        self.assertEqual(backend.checkpoint_calls, checkpoints_before)
        run_doc = json.loads(
            (revision_run / ".evidence" / "run.json").read_text(encoding="utf-8")
        )
        self.assertEqual(run_doc["transaction_revision"], 1)

        retry = _payload(
            await server.call_tool("apply_cfd_transaction", args("rev-2", 1))
        )
        self.assertEqual(retry["status"], "ok", retry)
        run_doc = json.loads(
            (revision_run / ".evidence" / "run.json").read_text(encoding="utf-8")
        )
        self.assertEqual(run_doc["transaction_revision"], 2)
        second_receipt = json.loads(
            (revision_run / str(retry["receipt"])).read_text(encoding="utf-8")
        )
        self.assertEqual(second_receipt["revision"], 2)
        self.assertEqual(second_receipt["previous_revision"], 1)

    async def test_invalid_revision_is_rejected_before_any_write(self):
        backend = _FakeBackend()
        revision_run = self.base / "invalid-revision-run"
        init_run(
            revision_run,
            mode="resume",
            decision="invalid revision guard",
            deliverables=["receipt"],
            time_model="steady",
            policy_mode="standard",
        )
        server = CompatSolveMCP(
            policy="standard", tool_profile="core", backends={"pyfluent": backend}
        )
        result = _payload(
            await server.call_tool(
                "apply_cfd_transaction",
                {
                    "run_dir": str(revision_run),
                    "idempotency_key": "bad-revision",
                    "patch_code": "session.settings.solution.methods = 'new'",
                    "expected_readback": {"solution.methods": "new"},
                    "revision": -1,
                },
            )
        )
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["error_code"], "invalid_arguments")
        self.assertEqual(result["repair"]["fields"], ["revision"])
        self.assertEqual(backend.run_codes, [])
        self.assertEqual(backend.checkpoint_calls, 0)
        run_doc = json.loads(
            (revision_run / ".evidence" / "run.json").read_text(encoding="utf-8")
        )
        self.assertEqual(run_doc["policy_mode"], "standard")
        self.assertNotIn("transaction_revision", run_doc)

    async def test_validation_failure_blocks_before_checkpoint_or_write(self):
        backend = _FakeBackend(validation="error")
        payload = await self._call(backend)
        self.assertEqual(payload["error_code"], "validation_failed")
        self.assertEqual(payload["transaction_status"], "aborted_validation")
        self.assertEqual(backend.checkpoint_calls, 0)
        self.assertEqual(backend.run_codes, [])
        receipt = self._receipt(payload)
        self.assertEqual(receipt["outcome"], "blocked")
        self.assertEqual(receipt["transaction_status"], "aborted_validation")
        self.assertEqual(receipt["verdict"], "BLOCKED")

    async def test_checkpoint_failure_blocks_before_write(self):
        backend = _FakeBackend(checkpoint="error")
        payload = await self._call(backend)
        self.assertEqual(payload["error_code"], "checkpoint_unavailable")
        self.assertEqual(payload["transaction_status"], "blocked")
        self.assertEqual(backend.checkpoint_calls, 1)
        self.assertEqual(backend.run_codes, [])
        receipt = self._receipt(payload)
        self.assertEqual(receipt["outcome"], "blocked")
        self.assertIsNone(receipt["checkpoint"])

    async def test_readback_mismatch_rolls_back_and_receipt_proves_it(self):
        backend = _FakeBackend(stale_readback=True)
        payload = await self._call(backend)
        self.assertEqual(payload["error_code"], "readback_mismatch")
        self.assertEqual(payload["transaction_status"], "rolled_back")
        self.assertEqual(payload["rollback_proof"]["ok"], True)
        self.assertEqual(backend.rollback_calls, 1)
        receipt = self._receipt(payload)
        self.assertEqual(payload["transaction_receipt"], receipt)
        self.assertEqual(receipt["transaction_status"], "rolled_back")
        self.assertEqual(receipt["outcome"], "failed")
        self.assertEqual(receipt["verdict"], "FAIL")
        self.assertTrue(receipt["rollback"]["ok"])

    async def test_bounded_verification_nan_rolls_back(self):
        backend = _FakeBackend(monitors=_nan_monitors())
        payload = await self._call(
            backend,
            verify_iters=5,
            verification_probe={"monitor_sets": ["residual"]},
        )
        self.assertEqual(payload["error_code"], "verification_failed")
        self.assertEqual(payload["transaction_status"], "rolled_back")
        self.assertEqual(payload["rollback_proof"]["ok"], True)
        self.assertEqual(backend.rollback_calls, 1)
        self.assertTrue(
            any("iterate(" in code for code in backend.run_codes)
        )
        receipt = self._receipt(payload)
        self.assertEqual(receipt["outcome"], "failed")
        self.assertTrue(receipt["verification"]["non_finite_monitor"])
        self.assertEqual(receipt["before_iteration"], 10)
        self.assertEqual(receipt["after_iteration"], 16)

    async def test_verification_accepts_canonical_live_monitor_payload(self):
        backend = _FakeBackend(monitors=_live_shape_monitors())
        payload = await self._call(
            backend,
            verify_iters=1,
            verification_probe={"monitor_sets": ["residual"]},
        )
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["transaction_status"], "committed")
        self.assertEqual(backend.rollback_calls, 0)
        self.assertEqual(
            payload["transaction_receipt"]["verification"]["requested_iters"], 1
        )

    async def test_verification_waits_for_first_monitor_frame(self):
        class DelayedMonitorBackend(_FakeBackend):
            def __init__(self):
                super().__init__()
                self.monitor_reads = 0

            async def get_monitors(self, *, monitor_sets=None):
                self.monitor_reads += 1
                if self.monitor_reads == 1:
                    return {
                        "status": "error",
                        "error_code": "monitors_unavailable",
                        "message": "stream not ready",
                    }
                return _live_shape_monitors()

        backend = DelayedMonitorBackend()
        payload = await self._call(
            backend,
            verify_iters=1,
            verification_probe={"monitor_sets": ["residual"]},
        )
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["transaction_status"], "committed")
        self.assertEqual(backend.monitor_reads, 2)

    async def test_verification_divergence_rolls_back(self):
        backend = _FakeBackend(monitors=_diverging_monitors())
        payload = await self._call(
            backend,
            verify_iters=5,
            verification_probe={"monitor_sets": ["residual"]},
        )
        self.assertEqual(payload["error_code"], "verification_failed")
        self.assertEqual(payload["transaction_status"], "rolled_back")
        self.assertEqual(payload["rollback_proof"]["ok"], True)
        self.assertIn(
            payload["autopilot"]["state"], {"pre_divergence", "diverged"}
        )

    async def test_verification_iterations_are_bounded(self):
        backend = _FakeBackend(monitors=_healthy_monitors())
        payload = await self._call(
            backend,
            verify_iters=201,
            verification_probe={"monitor_sets": ["residual"]},
        )
        self.assertEqual(payload["error_code"], "invalid_arguments")
        self.assertEqual(backend.run_codes, [])

    async def test_rollback_failure_is_distinct_and_never_committed(self):
        backend = _FakeBackend(stale_readback=True, rollback="error")
        payload = await self._call(backend)
        self.assertEqual(payload["error_code"], "transaction_rollback_failed")
        self.assertEqual(payload["transaction_status"], "failed")
        self.assertNotEqual(payload["transaction_status"], "rolled_back")
        self.assertEqual(payload["rollback_proof"]["ok"], False)
        self.assertEqual(payload["recovery"]["kind"], "escalate_human")
        receipt = self._receipt(payload)
        self.assertEqual(receipt["outcome"], "failed")
        self.assertEqual(receipt["transaction_status"], "failed")
        self.assertFalse(receipt["rollback"]["ok"])
        self.assertNotEqual(receipt.get("transaction_status"), "committed")

    async def test_snapshot_fallback_discloses_setup_only_rollback(self):
        backend = _FakeBackend(resilient=False, snapshot=True)
        payload = await self._call(backend, write_scope="settings")
        self.assertEqual(payload["status"], "ok")
        self.assertEqual(payload["transaction_status"], "committed")
        self.assertEqual(payload["checkpoint"]["mode"], "case-snapshot")
        self.assertEqual(backend.snapshot_calls, 1)
        disclosure = payload["snapshot_disclosure"]
        self.assertIn("mesh", disclosure)
        self.assertIn(".dat.h5", disclosure)
        receipt = self._receipt(payload)
        self.assertEqual(receipt["checkpoint"]["mode"], "case-snapshot")
        self.assertIn("mesh", receipt["checkpoint"]["disclosure"])
        self.assertIn(".dat.h5", receipt["checkpoint"]["disclosure"])

    async def test_snapshot_rollback_reports_its_disclosure(self):
        backend = _FakeBackend(
            resilient=False, snapshot=True, stale_readback=True
        )
        payload = await self._call(backend, write_scope="settings")
        self.assertEqual(payload["error_code"], "readback_mismatch")
        self.assertEqual(payload["transaction_status"], "rolled_back")
        self.assertEqual(backend.snapshot_apply_calls, 1)
        self.assertEqual(payload["rollback_proof"]["ok"], True)
        self.assertIn("mesh", payload["snapshot_disclosure"])
        self.assertIn(".dat.h5", payload["snapshot_disclosure"])
        receipt = self._receipt(payload)
        self.assertEqual(receipt["checkpoint"]["mode"], "case-snapshot")
        self.assertIn("mesh", receipt["rollback"]["detail"]["disclosure"])

    async def test_snapshot_cannot_stand_in_for_solution_rollback(self):
        backend = _FakeBackend(resilient=False, snapshot=True)
        payload = await self._call(backend, write_scope="solution")
        self.assertEqual(payload["error_code"], "snapshot_rollback_incompatible")
        self.assertEqual(payload["transaction_status"], "blocked")
        self.assertEqual(backend.snapshot_calls, 0)
        self.assertEqual(backend.run_codes, [])
        self.assertIn("mesh", payload["snapshot_disclosure"])
        self.assertIn(".dat.h5", payload["snapshot_disclosure"])
        receipt = self._receipt(payload)
        self.assertEqual(receipt["outcome"], "blocked")
        self.assertIsNone(receipt["checkpoint"])

    async def test_same_idempotency_key_replays_the_original_receipt(self):
        backend = _FakeBackend()
        first = await self._call(backend, idempotency_key="replay-key")
        second = await self._call(backend, idempotency_key="replay-key")
        self.assertEqual(first["status"], "ok")
        self.assertEqual(second["status"], "ok")
        self.assertEqual(first["transaction_receipt"], self._receipt(first))
        self.assertTrue(second["duplicate"])
        self.assertEqual(second["transaction_id"], first["transaction_id"])
        self.assertEqual(second["receipt"], first["receipt"])
        self.assertEqual(second["transaction_receipt"], first["transaction_receipt"])
        self.assertEqual(backend.checkpoint_calls, 1)
        self.assertEqual(len(backend.run_codes), 1)

    async def test_idempotency_key_reuse_for_other_patch_conflicts(self):
        backend = _FakeBackend()
        first = await self._call(backend, idempotency_key="conflict-key")
        self.assertEqual(first["status"], "ok")
        conflict = await self._call(
            backend,
            idempotency_key="conflict-key",
            patch_code="session.settings.solution.methods = 'other'",
        )
        self.assertEqual(conflict["error_code"], "idempotency_conflict")
        self.assertEqual(conflict["transaction_status"], "conflict")
        self.assertIn("target", conflict["details"]["conflicts"])
        self.assertEqual(len(backend.run_codes), 1)

    async def test_concurrent_transaction_contends_without_queueing(self):
        backend = _FakeBackend()
        backend.entered = asyncio.Event()
        backend.gate = asyncio.Event()
        first_task = asyncio.create_task(
            self._call(backend, idempotency_key="contention-a")
        )
        await asyncio.wait_for(backend.entered.wait(), timeout=10)
        contended = await self._call(backend, idempotency_key="contention-b")
        self.assertEqual(contended["error_code"], "transaction_contention")
        self.assertEqual(contended["transaction_status"], "contended")
        self.assertEqual(contended["recovery"]["kind"], "retry")
        backend.gate.set()
        first = await asyncio.wait_for(first_task, timeout=10)
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["transaction_status"], "committed")
        self.assertEqual(backend.checkpoint_calls, 1)

    async def test_empty_monitor_sets_cannot_bypass_verification(self):
        backend = _FakeBackend()
        payload = await self._call(
            backend,
            expected_readback=None,
            verification_probe=None,
            monitor_sets=[],
            verify_iters=0,
        )
        self.assertEqual(payload["status"], "error")
        self.assertEqual(payload["error_code"], "invalid_arguments")
        self.assertIn("monitor_sets", payload["argument_errors"])
        self.assertEqual(backend.run_codes, [])

    async def test_fluent_tui_error_message_is_preserved_in_transaction_failure(self):
        from types import SimpleNamespace

        backend = _FakeBackend()

        async def _tui_error(code: str):
            backend.run_codes.append(code)
            return SimpleNamespace(
                status="error",
                error_code="fluent_tui_error",
                message="Error: invalid inlet velocity zone",
                stdout="Error: invalid inlet velocity zone\n",
                stderr="",
            )

        backend.run_code = _tui_error
        payload = await self._call(backend, idempotency_key="tui-err-1")
        self.assertEqual(payload["status"], "error")
        self.assertIn("invalid inlet velocity zone", payload["message"])


if __name__ == "__main__":
    unittest.main()

"""AT-3: bypass-matrix tests for the Approved Transaction boundary.

These exercise real MCP ``tools/call`` / handler behavior over a temporary
Evidence Store run and fake backends: no Fluent session or license is needed.
Every Fluent Write path must either route through the Approved Transaction and
its Permission Grant/checkpoint/readback lifecycle or be rejected before any
backend mutation. Session/host operations keep their explicit classification.
"""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "packages" / "omp-fluent-mcp" / "src"
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (ROOT, SCRIPTS, SRC):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.permission_grant import create_grant  # noqa: E402

from pyfluent_mcp_compat import tool_registry  # noqa: E402
from pyfluent_mcp_compat.live_profile import verify_profile_live  # noqa: E402
from pyfluent_mcp_compat.server import CompatSolveMCP  # noqa: E402


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


class _MatrixBackend:
    """Fake solver backend that records every mutating/read seam call."""

    def __init__(self) -> None:
        self.state = {
            "solution.methods": "old",
            "mesh.case_file": None,
            "resilient.enabled": True,
            "resilient.last_op": None,
            "results.report.generated": False,
        }
        self.run_codes: list[str] = []
        self.validate_calls: list[str] = []
        self.apply_snapshot_calls: list[tuple[str, bool]] = []
        self.capture_snapshot_calls: list[str] = []
        self.resilient_calls: list[tuple[str, str | None]] = []
        self.checkpoint_calls = 0

    def is_connected(self) -> bool:
        return True

    async def validate_code(self, code: str) -> SimpleNamespace:
        self.validate_calls.append(code)
        return SimpleNamespace(status="ok", error_code=None, message="ok")

    async def get_state(self, paths: list[str] | None = None) -> dict:
        return {path: self.state.get(path) for path in (paths or [])}

    async def run_code(self, code: str) -> SimpleNamespace:
        self.run_codes.append(code)
        if "generate_simulation_report" in code:
            self.state["results.report.generated"] = True
            return SimpleNamespace(
                status="ok", stdout="generated", stderr="", error_code=None,
                return_value=None,
            )
        return SimpleNamespace(
            status="ok", stdout="exported", stderr="", error_code=None,
            return_value=None,
        )

    async def capture_snapshot(
        self, *, out_file: str, overwrite: bool = False
    ) -> dict:
        del overwrite
        path = Path(out_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"snapshot")
        self.capture_snapshot_calls.append(str(path))
        return {
            "status": "ok",
            "action": "capture",
            "out_file": str(path),
            "sha256": "snapshot-sha",
            "size": 8,
        }

    async def apply_snapshot(
        self, *, case_file: str, include_mesh: bool = True
    ) -> dict:
        self.apply_snapshot_calls.append((case_file, include_mesh))
        self.state["mesh.case_file"] = case_file
        return {
            "status": "ok",
            "action": "apply",
            "applied": True,
            "case_file": case_file,
            "include_mesh": bool(include_mesh),
        }

    async def resilient_control(
        self,
        *,
        action: str,
        name: str | None = None,
        timeout: float | None = None,
        clear_events: bool = False,
        resync: bool = True,
    ) -> dict:
        del timeout, clear_events, resync
        self.resilient_calls.append((action, name))
        if action == "checkpoint":
            self.checkpoint_calls += 1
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
            self.state["solution.methods"] = "restored"
            return {
                "status": "ok",
                "action": "rollback",
                "restored": True,
                "checkpoint": {
                    "name": name or "restored",
                    "path": f".evidence/checkpoints/{name or 'restored'}.cas.h5",
                },
            }
        if action == "undo":
            self.state["resilient.last_op"] = "undo"
            return {"status": "ok", "action": "undo", "operation": {"op": "undo"}}
        if action == "redo":
            self.state["resilient.last_op"] = "redo"
            return {"status": "ok", "action": "redo", "operation": {"op": "redo"}}
        if action == "disable":
            self.state["resilient.enabled"] = False
            return {"status": "ok", "action": "disable", "resilient": False}
        if action == "status":
            return {
                "status": "ok",
                "resilient": bool(self.state.get("resilient.enabled", True)),
                "pool_size": 1,
            }
        if action == "events":
            return {"status": "ok", "events": [], "returned": 0}
        return {"status": "ok", "action": action}


class BypassMatrixWireTests(unittest.IsolatedAsyncioTestCase):
    def _new_run(self, *, scope: str | None = "write-approved") -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run_dir = Path(tmp.name) / "run"
        init_run(
            run_dir,
            mode="post-only",
            decision="AT-3 bypass matrix Approved Transaction test",
        )
        if scope is not None:
            create_grant(run_dir, grantor="at3-test-human", scope=scope)
        return run_dir

    async def _call(self, backend: _MatrixBackend, tool: str, args: dict) -> dict:
        server = CompatSolveMCP(backends={"pyfluent": backend})
        return _payload(await server.call_tool(tool, args))

    def _transaction_args(self, run_dir: Path, **overrides) -> dict:
        args = {
            "run_dir": str(run_dir),
            "step_id": "validate_setup",
            "capability": "fluent-write",
            "idempotency_key": "at3-key",
        }
        args.update(overrides)
        return args

    def _assert_receipt_recorded(self, run_dir: Path, payload: dict) -> dict:
        self.assertEqual(payload["status"], "ok", payload)
        self.assertEqual(payload["transaction_status"], "committed", payload)
        receipt_path = run_dir / str(payload["receipt"])
        self.assertTrue(receipt_path.is_file(), receipt_path)
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        self.assertEqual(receipt["outcome"], "applied")
        self.assertEqual(receipt["verdict"], "EVIDENCE-COMPLETE")
        self.assertEqual(receipt["step"], "validate_setup")
        self.assertEqual(receipt["capability"], "fluent-write")
        return receipt

    async def test_public_run_code_is_rejected_before_solver_contact(self):
        backend = _MatrixBackend()
        server = CompatSolveMCP(backends={"pyfluent": backend})
        for code in (
            "session.settings.solution.methods = 'new'",
            "solver.settings.solution.run_calculation.iterate(iter_count=1)",
            "print('read-only looking code is still rejected')",
        ):
            with self.subTest(code=code):
                payload = _payload(
                    await server.call_tool("run_code", {"code": code})
                )
                self.assertEqual(payload["status"], "error")
                self.assertEqual(payload["error_code"], "run_code_disabled")
                self.assertEqual(payload["tool"], "run_code")
                self.assertEqual(
                    payload["recovery"]["next_tool"], "apply_cfd_transaction"
                )
                self.assertIn("Approved Transaction", payload["message"])
        self.assertEqual(backend.run_codes, [])
        self.assertEqual(backend.validate_calls, [])
        self.assertEqual(backend.checkpoint_calls, 0)

        # The rejection is a policy response, not a live-session failure.
        offline = _payload(
            await CompatSolveMCP().call_tool("run_code", {"code": "print(1)"})
        )
        self.assertEqual(offline["error_code"], "run_code_disabled")
        self.assertEqual(offline["recovery"]["next_tool"], "apply_cfd_transaction")

    async def test_case_snapshot_apply_requires_grant_and_transaction(self):
        backend = _MatrixBackend()
        snapshot = self._new_run() / "unused.snapshot.cas.h5"
        ungranted = await self._call(
            backend,
            "case_snapshot",
            {"action": "apply", "case_file": str(snapshot), "run_dir": str(self._new_run())},
        )
        self.assertEqual(ungranted["status"], "error")
        self.assertEqual(ungranted["error_code"], "invalid_arguments")
        self.assertTrue(ungranted["approved_transaction_required"])
        missing = set(ungranted["missing_required_fields"])
        self.assertTrue(
            {"step_id", "capability", "idempotency_key"} <= missing, missing
        )
        self.assertIn(
            "expected_readback|verification_probe",
            ungranted["missing_required_fields"],
        )
        self.assertEqual(backend.apply_snapshot_calls, [])

        read_only_run = self._new_run(scope="read-only")
        denied = await self._call(
            backend,
            "case_snapshot",
            {
                "action": "apply",
                "case_file": str(snapshot),
                "expected_readback": {"mesh.case_file": str(snapshot)},
                **self._transaction_args(read_only_run),
            },
        )
        self.assertEqual(denied["status"], "error")
        self.assertEqual(denied["error_code"], "permission_denied")
        self.assertEqual(backend.apply_snapshot_calls, [])
        self.assertEqual(backend.checkpoint_calls, 0)

        granted_run = self._new_run()
        committed = await self._call(
            backend,
            "case_snapshot",
            {
                "action": "apply",
                "case_file": str(snapshot),
                "include_mesh": True,
                "expected_readback": {"mesh.case_file": str(snapshot)},
                **self._transaction_args(granted_run),
            },
        )
        receipt = self._assert_receipt_recorded(granted_run, committed)
        self.assertEqual(committed["action"], "apply")
        self.assertEqual(committed["applied"], True)
        self.assertEqual(backend.apply_snapshot_calls, [(str(snapshot), True)])
        self.assertEqual(backend.checkpoint_calls, 1)
        self.assertEqual(receipt["target"].split(":")[0], "case_snapshot")

    async def test_case_snapshot_capture_stays_artifact_operation_with_evidence(
        self,
    ):
        backend = _MatrixBackend()
        run_dir = self._new_run(scope="read-only")
        target = run_dir / ".evidence" / "v1" / "artifacts" / "snapshot.cas.h5"
        result = await self._call(
            backend,
            "case_snapshot",
            {
                "action": "capture",
                "out_file": str(target),
                "run_dir": str(run_dir),
            },
        )
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["action"], "capture")
        self.assertEqual(backend.capture_snapshot_calls, [str(target)])
        self.assertEqual(backend.checkpoint_calls, 0)
        self.assertFalse(result["ephemeral"])
        self.assertTrue((run_dir / result["receipt"]).is_file())

    async def test_resilient_state_changes_require_transaction(self):
        snapshot_cases = {
            "rollback": (
                {"solution.methods": "restored"},
                "cp1",
                "solution.methods",
                "restored",
            ),
            "undo": (
                {"resilient.last_op": "undo"},
                None,
                "resilient.last_op",
                "undo",
            ),
            "redo": (
                {"resilient.last_op": "redo"},
                None,
                "resilient.last_op",
                "redo",
            ),
            "disable": (
                {"resilient.enabled": False},
                None,
                "resilient.enabled",
                False,
            ),
        }
        for action, (_state, name, path, expected) in snapshot_cases.items():
            with self.subTest(action=action):
                backend = _MatrixBackend()
                ungranted = await self._call(
                    backend,
                    "resilient_control",
                    {"action": action, "name": name},
                )
                self.assertEqual(ungranted["status"], "error")
                self.assertEqual(ungranted["error_code"], "invalid_arguments")
                self.assertTrue(ungranted["approved_transaction_required"])
                self.assertEqual(backend.resilient_calls, [])

                read_only_run = self._new_run(scope="read-only")
                denied = await self._call(
                    backend,
                    "resilient_control",
                    {
                        "action": action,
                        "name": name,
                        "expected_readback": {path: expected},
                        **self._transaction_args(read_only_run),
                    },
                )
                self.assertEqual(denied["error_code"], "permission_denied")
                self.assertEqual(backend.resilient_calls, [])
                self.assertEqual(backend.checkpoint_calls, 0)

                granted_run = self._new_run()
                committed = await self._call(
                    backend,
                    "resilient_control",
                    {
                        "action": action,
                        "name": name,
                        "expected_readback": {path: expected},
                        **self._transaction_args(
                            granted_run,
                            idempotency_key=f"at3-{action}",
                        ),
                    },
                )
                receipt = self._assert_receipt_recorded(granted_run, committed)
                self.assertEqual(committed["action"], action)
                self.assertIn((action, name), backend.resilient_calls)
                self.assertEqual(backend.checkpoint_calls, 1)
                self.assertIn(
                    f"resilient_control:{action}",
                    receipt["target"],
                )

    async def test_resilient_artifact_actions_need_no_grant_and_keep_evidence(
        self,
    ):
        backend = _MatrixBackend()
        run_dir = self._new_run(scope="read-only")
        status = await self._call(
            backend,
            "resilient_control",
            {"action": "status", "run_dir": str(run_dir)},
        )
        self.assertEqual(status["status"], "ok", status)
        self.assertNotIn("transaction_status", status)
        self.assertTrue((run_dir / status["receipt"]).is_file())

        events = await self._call(
            backend,
            "resilient_control",
            {"action": "events", "run_dir": str(run_dir)},
        )
        self.assertEqual(events["status"], "ok", events)
        self.assertNotIn("transaction_status", events)

        checkpoint = await self._call(
            backend,
            "resilient_control",
            {
                "action": "checkpoint",
                "name": "artifact-cp",
                "run_dir": str(run_dir),
            },
        )
        self.assertEqual(checkpoint["status"], "ok", checkpoint)
        self.assertEqual(checkpoint["checkpoint"]["name"], "artifact-cp")
        self.assertNotIn("transaction_status", checkpoint)
        self.assertTrue((run_dir / checkpoint["receipt"]).is_file())
        self.assertEqual(backend.checkpoint_calls, 1)

    async def test_simulation_report_generate_requires_transaction_but_export_does_not(
        self,
    ):
        backend = _MatrixBackend()
        args = {
            "action": "generate",
            "report_name": "at3-report",
            "expected_readback": {"results.report.generated": True},
        }
        ungranted = await self._call(
            backend,
            "simulation_report",
            {**args, "run_dir": str(self._new_run())},
        )
        self.assertEqual(ungranted["status"], "error")
        self.assertEqual(ungranted["error_code"], "invalid_arguments")
        self.assertTrue(ungranted["approved_transaction_required"])
        self.assertEqual(backend.run_codes, [])

        read_only_run = self._new_run(scope="read-only")
        denied = await self._call(
            backend,
            "simulation_report",
            {**args, **self._transaction_args(read_only_run)},
        )
        self.assertEqual(denied["error_code"], "permission_denied")
        self.assertEqual(backend.run_codes, [])

        granted_run = self._new_run()
        committed = await self._call(
            backend,
            "simulation_report",
            {**args, **self._transaction_args(granted_run, idempotency_key="at3-report")},
        )
        receipt = self._assert_receipt_recorded(granted_run, committed)
        self.assertEqual(committed["action"], "generate")
        self.assertEqual(committed["report_name"], "at3-report")
        self.assertTrue(backend.state["results.report.generated"])
        self.assertEqual(len(backend.run_codes), 1)
        self.assertIn("generate_simulation_report", backend.run_codes[0])
        self.assertIn("simulation_report:generate", receipt["target"])

        export_backend = _MatrixBackend()
        export_dir = self._new_run() / "export-html"
        exported = await self._call(
            export_backend,
            "simulation_report",
            {
                "action": "export_html",
                "report_name": "at3-report",
                "output_path": str(export_dir),
            },
        )
        self.assertEqual(exported["action"], "export_html", exported)
        self.assertNotIn("transaction_status", exported)
        self.assertEqual(len(export_backend.run_codes), 1)
        self.assertIn("export_simulation_report_as_html", export_backend.run_codes[0])
        self.assertEqual(export_backend.resilient_calls, [])

    async def test_classification_keeps_session_and_host_operations_out_of_writes(
        self,
    ):
        fluent_writes = tool_registry.fluent_write_tools()
        session_control = tool_registry.session_control_tools()
        writes_output = tool_registry.writes_output_tools()
        for name in (
            "set_exposure_level",
            "switch_to_solver",
            "interrupt_solver",
            "journal_control",
            "compare_files",
        ):
            with self.subTest(tool=name):
                self.assertNotIn(name, fluent_writes)
                self.assertIn(name, session_control)
        self.assertNotIn("simulation_report", fluent_writes)
        self.assertIn("simulation_report", writes_output)
        self.assertIn("journal_control", writes_output)
        self.assertIn("apply_cfd_transaction", fluent_writes)
        self.assertIn("case_snapshot", fluent_writes)
        self.assertIn("resilient_control", fluent_writes)
        self.assertIn("run_code", fluent_writes)


class LiveProfileReadOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_verify_profile_live_executes_no_fluent_write(self):
        forbidden_fragments = (
            "hybrid_initialize",
            "iterate(",
            "write_case_data",
            "check_verbosity =",
        )
        instances: list[_ReadOnlyLiveBackend] = []

        class _ReadOnlyLiveBackend:
            def __init__(self) -> None:
                self.closed = False
                self.codes: list[str] = []
                instances.append(self)

            async def connect(self, **kwargs) -> SimpleNamespace:
                del kwargs
                return SimpleNamespace(status="ok", message="ok")

            async def validate_code(self, code: str) -> SimpleNamespace:
                return SimpleNamespace(status="ok", error_code=None, message="ok")

            async def run_code(self, code: str) -> SimpleNamespace:
                self.codes.append(code)
                for fragment in forbidden_fragments:
                    if fragment in code:
                        return SimpleNamespace(
                            status="error",
                            error_code="write_forbidden",
                            stderr=f"forbidden write fragment {fragment}",
                            return_value=None,
                        )
                if "scalar_fields.range('pressure')" in code:
                    return SimpleNamespace(
                        status="ok",
                        error_code=None,
                        stderr="",
                        return_value=[1.0, 2.0],
                    )
                return SimpleNamespace(
                    status="ok", error_code=None, stderr="", return_value=None
                )

            async def get_state(self, *, paths, key=None) -> dict:
                del key
                return {paths[0]: 0}

            async def disconnect(self) -> None:
                self.closed = True

        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            mesh = base / "mesh.msh.h5"
            mesh.write_bytes(b"mesh")
            run_dir = base / "run"
            result = await verify_profile_live(
                mesh=mesh,
                run_dir=run_dir,
                product_version="24.2",
                iterations=2,
                backend_factory=_ReadOnlyLiveBackend,
            )
            self.assertFalse((run_dir / "checkpoints").exists())
            self.assertEqual(list(run_dir.glob("*.cas.h5")), [])
            self.assertEqual(list(run_dir.glob("*.dat.h5")), [])
        self.assertEqual(result["status"], "EVIDENCE-COMPLETE", result)
        self.assertTrue(result["read_only"])
        self.assertEqual(result["mode"], "read-only")
        self.assertEqual(result["iterations_executed"], 0)
        self.assertEqual(len(instances), 2)
        self.assertTrue(all(item.closed for item in instances))
        all_codes = [code for item in instances for code in item.codes]
        self.assertTrue(any("read_case" in code for code in all_codes))
        for code in all_codes:
            for fragment in forbidden_fragments:
                self.assertNotIn(fragment, code)


if __name__ == "__main__":
    unittest.main()

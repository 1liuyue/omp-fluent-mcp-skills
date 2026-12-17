"""ER-2: remaining producers, sanitization, schemas and anti-map guard.

These are public-behavior checks over the real in-process MCP servers and the
producer entry points: every failure path returns the unified Error Evidence
Receipt, public messages are sanitized with bounded diagnostics, FastMCP output
schemas accept the envelope, and error-class tables cannot return.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
SCRIPTS = SRC
PACKAGE = SRC / "pyfluent_mcp_compat"
for _path in (str(SRC), str(ROOT), str(SCRIPTS)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import jsonschema  # noqa: E402

from ansys.fluent.mcp.common.models import TypedError  # noqa: E402
from omp_platform.checks.init_run import init_run  # noqa: E402
from omp_platform.permission_grant import create_grant  # noqa: E402

from pyfluent_mcp_compat import tool_registry  # noqa: E402
from pyfluent_mcp_compat.adapter_dpf import dpf_probe_results_tool  # noqa: E402
from pyfluent_mcp_compat.backend import CompatPyFluentBackend  # noqa: E402
from pyfluent_mcp_compat.error_receipt import (  # noqa: E402
    DIAGNOSTIC_LIMIT,
    ENVELOPE_FIELDS,
    ERROR_CLASSES,
    SAFE_MESSAGE_LIMIT,
    error_envelope,
    error_output_schema,
    recovery_directive,
)
from pyfluent_mcp_compat.error_receipt_typed import (  # noqa: E402
    ErrorReceipt,
    ReceiptError,
    receipt_guard,
)
from pyfluent_mcp_compat.server import CompatSolveMCP  # noqa: E402
from pyfluent_mcp_compat.tool_transaction import (  # noqa: E402
    ApprovedTransactionRequest,
    execute_approved_transaction,
)
from pyfluent_mcp_compat.toolkit_server import create_toolkit_server  # noqa: E402

CORE = set(ENVELOPE_FIELDS)
FORBIDDEN_MAP_NAMES = (
    "_ERROR_CLASS",
    "ERROR_CLASS_MAP",
    "ERROR_CLASSES_BY_CODE",
    "ERROR_CODE_TO_CLASS",
    "_ERROR_CODE_CLASS",
)


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


def _assert_envelope(
    case: unittest.TestCase, payload: dict, *, require_identity: bool = False
) -> None:
    required = CORE if require_identity else CORE - {"tool", "route"}
    case.assertEqual(required, required & set(payload), sorted(required - set(payload)))
    case.assertEqual(payload["status"], "error")
    case.assertIn(payload["error_class"], ERROR_CLASSES)
    case.assertIsInstance(payload["recovery"], dict)
    case.assertIn(payload["recovery"]["kind"], {
        "retry", "wait", "fix_arguments", "confirm", "reconnect",
        "rollback", "escalate_human", "none",
    })
    case.assertIsInstance(payload["details"], dict)
    case.assertIn(payload["ephemeral"], (True, False))


def _classification_violations(source: str) -> list[str]:
    """Static guard: bare error dicts and private error-code maps are rejected."""
    tree = ast.parse(source)
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                name = target.id if isinstance(target, ast.Name) else getattr(target, "attr", "")
                if any(token in name.upper() for token in FORBIDDEN_MAP_NAMES):
                    problems.append(f"line {node.lineno}: forbidden error-class map {name}")
                value = node.value
                if isinstance(value, ast.Dict) and value.keys:
                    keys = [k.value for k in value.keys if isinstance(k, ast.Constant)]
                    values = [v.value for v in value.values if isinstance(v, ast.Constant)]
                    if (
                        keys
                        and all(isinstance(k, str) for k in keys)
                        and values
                        and len(values) == len(value.values)
                        and set(values) <= set(ERROR_CLASSES)
                    ):
                        problems.append(
                            f"line {node.lineno}: private error-code classification map {name}"
                        )
        if isinstance(node, ast.Dict):
            keys = {
                k.value
                for k in node.keys
                if isinstance(k, ast.Constant) and isinstance(k.value, str)
            }
            if "error_code" in keys and "error_class" not in keys:
                parent = parents.get(node)
                diagnostic_child = (
                    isinstance(parent, ast.Dict)
                    and any(
                        isinstance(key, ast.Constant)
                        and key.value == "diagnostic"
                        and value is node
                        for key, value in zip(parent.keys, parent.values)
                    )
                )
                if not diagnostic_child:
                    problems.append(
                        f"line {node.lineno}: bare error_code dict without error_class"
                    )
    return problems


class StaticClassificationGuardTests(unittest.TestCase):
    def test_no_bare_error_dict_or_private_error_class_map_remains(self):
        violations: list[str] = []
        for path in sorted(PACKAGE.rglob("*.py")):
            source = path.read_text(encoding="utf-8")
            for problem in _classification_violations(source):
                violations.append(f"{path.relative_to(PACKAGE)}: {problem}")
        self.assertEqual(violations, [])

    def test_scanner_fails_a_new_unclassified_code(self):
        new_code = (
            "def handler():\n"
            "    return {'status': 'error', 'error_code': 'brand_new_code', 'message': 'x'}\n"
            "_ERROR_CLASS = {'brand_new_code': 'validation'}\n"
        )
        problems = _classification_violations(new_code)
        self.assertTrue(any("bare error_code" in item for item in problems), problems)
        self.assertTrue(any("forbidden error-class map" in item for item in problems), problems)


class SanitizationTests(unittest.TestCase):
    def test_message_excludes_paths_server_info_license_and_full_stderr(self):
        raw = (
            "failed at C:\\Users\\alice\\case.cas.h5 and /home/alice/data/case.dat\n"
            "server_info_file=C:/tmp/server_info.json\n"
            "ANSYSLMD_LICENSE_FILE=1055@license-host\n"
            "Traceback (most recent call last):\n"
            + "\n".join(f"  File line {index}" for index in range(80))
        )
        payload = error_envelope(
            error_code="probe_failed",
            message=raw,
            error_class="probe",
            recovery=recovery_directive("retry", retryable=True),
            details={
                "stderr": "E:\\secret\\solver.log\n" + ("x" * 4000),
                "available_fields": ["pressure"],
            },
        )
        self.assertNotIn("alice", payload["message"])
        self.assertNotIn("C:\\", payload["message"])
        self.assertNotIn("/home/", payload["message"])
        self.assertNotIn("server_info", payload["message"])
        self.assertNotIn("1055@", payload["message"])
        self.assertNotIn("ANSYSLMD", payload["message"])
        self.assertNotIn("\n", payload["message"])
        self.assertLessEqual(len(payload["message"]), SAFE_MESSAGE_LIMIT)
        self.assertEqual(payload["details"]["available_fields"], ["pressure"])
        diagnostic = payload["details"]["diagnostic"]
        self.assertIn("stderr", diagnostic)
        self.assertLessEqual(len(diagnostic["stderr"]), DIAGNOSTIC_LIMIT)
        self.assertLessEqual(len(diagnostic["message"]), DIAGNOSTIC_LIMIT)
        self.assertNotIn("stderr", payload["details"])

    def test_typed_receipt_model_dump_stays_sanitized_and_typed(self):
        receipt = ErrorReceipt(
            error_code="x",
            message="failed at C:\\Users\\alice\\case.cas.h5\nstderr line 2",
            error_class="internal",
            recovery=recovery_directive("none"),
            details={"stderr": "y" * 2000},
        )
        self.assertIsInstance(receipt, TypedError)
        dumped = receipt.model_dump()
        self.assertNotIn("alice", dumped["message"])
        self.assertNotIn("\n", dumped["message"])
        self.assertLessEqual(len(dumped["details"]["diagnostic"]["stderr"]), DIAGNOSTIC_LIMIT)
        self.assertEqual(dumped["error_class"], "internal")


class ClosureToolkitWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_server_closure_and_toolkit_errors_are_unified_envelopes(self):
        server = CompatSolveMCP()
        toolkit = create_toolkit_server()

        cases = [
            (server, "set_workflow_phase", {"phase": "bogus"}),
            (server, "simulation_report", {"action": "bogus"}),
            (toolkit, "cfd_preflight", {"action": "bogus", "params": {}}),
        ]
        for target, tool, args in cases:
            with self.subTest(tool=tool):
                payload = _payload(await target.call_tool(tool, args))
                _assert_envelope(self, payload, require_identity=True)
                self.assertEqual(payload["tool"], tool)
                self.assertNotIn("unknown", payload["error_class"])
        self.assertEqual(
            _payload(await server.call_tool("set_workflow_phase", {"phase": "bogus"}))["route"],
            tool_registry.COMPAT_ROUTE,
        )
        self.assertEqual(
            _payload(await toolkit.call_tool("cfd_preflight", {"action": "bogus", "params": {}}))["route"],
            tool_registry.TOOLKIT_ROUTE,
        )

    async def test_toolkit_uncaught_exception_returns_sanitized_envelope(self):
        toolkit = create_toolkit_server()
        message = "boom at C:\\Users\\alice\\secret.cas.h5 ANSYSLMD_LICENSE_FILE=1055@host\n" + "stack\n" * 100
        with patch(
            "pyfluent_mcp_compat.tool_workflow.compose_publication_figure",
            side_effect=RuntimeError(message),
        ):
            payload = _payload(
                await toolkit.call_tool(
                    "cfd_audit_figure",
                    {"action": "compose_publication_figure", "params": {}},
                )
            )
        _assert_envelope(self, payload, require_identity=True)
        self.assertEqual(payload["error_code"], "internal_error")
        self.assertEqual(payload["error_class"], "internal")
        self.assertEqual(payload["tool"], "cfd_audit_figure")
        self.assertEqual(payload["route"], tool_registry.TOOLKIT_ROUTE)
        self.assertNotIn("alice", payload["message"])
        self.assertNotIn("1055@", payload["message"])
        self.assertIn("diagnostic", payload["details"])

    async def test_official_tool_exception_uses_receipt_guard(self):
        server = CompatSolveMCP()
        payload = _payload(
            await server.call_tool("connect", {"backend_kind": "bogus"})
        )
        _assert_envelope(self, payload, require_identity=True)
        self.assertEqual(payload["error_code"], "invalid_arguments")
        self.assertEqual(payload["error_class"], "precondition")
        self.assertEqual(payload["tool"], "connect")
        self.assertEqual(payload["route"], tool_registry.COMPAT_ROUTE)

    async def test_summarize_setup_failure_keeps_diagnostic_separate(self):
        backend = AsyncMock()
        backend.is_connected = lambda: True
        backend.run_code = AsyncMock(
            return_value=SimpleNamespace(
                status="error",
                stderr="C:\\Users\\alice\\secret.cas.h5\n" + ("e" * 3000),
            )
        )
        server = CompatSolveMCP(backends={"pyfluent": backend})
        payload = _payload(await server.call_tool("summarize_setup", {}))
        _assert_envelope(self, payload, require_identity=True)
        self.assertEqual(payload["error_code"], "report_failed")
        self.assertEqual(payload["error_class"], "internal")
        self.assertNotIn("alice", payload["message"])
        self.assertNotIn("eee", payload["message"])
        self.assertLessEqual(
            len(payload["details"]["diagnostic"]["stderr"]), DIAGNOSTIC_LIMIT
        )


class GuardTypedErrorOwnershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_unclassified_typed_error_is_guard_owned_not_relabeled(self):
        original_code = "private_producer_code"
        original_message = "producer failed at C:\\Users\\alice\\case.cas.h5"

        @receipt_guard(tool="example", route=tool_registry.COMPAT_ROUTE)
        async def handler() -> TypedError:
            return TypedError(
                error_code=original_code,
                message=original_message,
                details={"gate": "G2"},
            )

        receipt = await handler()
        payload = receipt.envelope()
        _assert_envelope(self, payload, require_identity=True)
        self.assertEqual(payload["error_code"], "unclassified_typed_error")
        self.assertNotEqual(payload["error_code"], original_code)
        self.assertEqual(payload["error_class"], "internal")
        self.assertEqual(payload["recovery"]["kind"], "escalate_human")
        self.assertNotIn(original_code, payload["error_code"])
        self.assertNotIn("alice", payload["message"])
        diagnostic = payload["details"]["diagnostic"]
        self.assertEqual(diagnostic["error_code"], original_code)
        self.assertEqual(diagnostic["message"], original_message)
        self.assertLessEqual(len(diagnostic["message"]), DIAGNOSTIC_LIMIT)
        self.assertNotIn("gate", payload["details"])

    async def test_declared_typed_error_projects_producer_declarations(self):
        class DeclaredTypedError(TypedError):
            error_class: str
            recovery: dict

        @receipt_guard(tool="example", route=tool_registry.COMPAT_ROUTE)
        async def handler() -> TypedError:
            return DeclaredTypedError(
                error_code="producer_denied",
                message="needs approval",
                details={"gate": "G2"},
                error_class="permission",
                recovery=recovery_directive("escalate_human"),
            )

        receipt = await handler()
        payload = receipt.envelope()
        _assert_envelope(self, payload, require_identity=True)
        self.assertEqual(payload["error_code"], "producer_denied")
        self.assertEqual(payload["error_class"], "permission")
        self.assertEqual(payload["recovery"]["kind"], "escalate_human")
        self.assertEqual(payload["details"]["gate"], "G2")

    async def test_error_receipt_passes_through_with_identity_only(self):
        original = ErrorReceipt(
            error_code="producer_owned",
            message="producer declared failure",
            error_class="integrity",
            recovery=recovery_directive("retry", retryable=True),
        )

        @receipt_guard(tool="example", route=tool_registry.COMPAT_ROUTE)
        async def handler() -> ErrorReceipt:
            return original

        receipt = await handler()
        self.assertIs(receipt, original)
        payload = receipt.envelope()
        _assert_envelope(self, payload, require_identity=True)
        self.assertEqual(payload["error_code"], "producer_owned")
        self.assertEqual(payload["error_class"], "integrity")
        self.assertEqual(payload["tool"], "example")
        self.assertEqual(payload["route"], tool_registry.COMPAT_ROUTE)


class ProducerRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_backend_failure_paths_are_classified_and_sanitized(self):
        backend = CompatPyFluentBackend()
        backend._solver = SimpleNamespace()
        invalid = await backend.get_field_data(
            field_name="temperature", surfaces=[]
        )
        _assert_envelope(self, invalid)
        self.assertEqual(invalid["error_class"], "precondition")

        not_meshing = await backend.switch_to_solver()
        _assert_envelope(self, not_meshing)
        self.assertEqual(not_meshing["error_code"], "not_meshing_session")

        class _Boom:
            def surfaces(self):
                raise RuntimeError(
                    "failed at C:\\Users\\alice\\case.cas.h5 license 1055@host\n"
                    + "err\n" * 200
                )

        backend._solver = SimpleNamespace(
            fields=SimpleNamespace(field_data=_Boom())
        )
        boom = await backend.get_field_data(
            field_name="temperature", surfaces=["inlet"]
        )
        _assert_envelope(self, boom)
        self.assertEqual(boom["error_code"], "field_data_unavailable")
        self.assertNotIn("alice", boom["message"])
        self.assertNotIn("1055@", boom["message"])
        self.assertLessEqual(
            len(boom["details"]["diagnostic"]["message"]), DIAGNOSTIC_LIMIT
        )

    async def test_worker_failure_paths_are_unified_envelopes(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = await dpf_probe_results_tool(
                None,
                cas=str(Path(directory) / "missing.cas.h5"),
                dat=str(Path(directory) / "missing.dat.h5"),
            )
        _assert_envelope(self, missing)
        self.assertEqual(missing["error_code"], "input_missing")
        self.assertEqual(missing["error_class"], "precondition")

        missing_env_patch = {
            key: value
            for key, value in os.environ.items()
            if key != "OMP_PYFLUENT_DPF_PYTHON"
        }
        with patch.dict(
            os.environ,
            {**missing_env_patch, "AWP_ROOT242": directory},
            clear=True,
        ):
            with tempfile.TemporaryDirectory() as tmp:
                cas = Path(tmp) / "a.cas.h5"
                dat = Path(tmp) / "a.dat.h5"
                cas.write_bytes(b"x")
                dat.write_bytes(b"x")
                env_error = await dpf_probe_results_tool(
                    None, cas=str(cas), dat=str(dat)
                )
        _assert_envelope(self, env_error)
        self.assertEqual(env_error["error_code"], "environment_not_configured")
        self.assertEqual(env_error["error_class"], "configuration")

    async def test_transaction_failure_preserves_transaction_payload(self):
        class _InvalidBackend:
            async def validate_code(self, code):
                return {"valid": False, "message": "bad code"}

        with tempfile.TemporaryDirectory() as directory:
            run_dir = Path(directory) / "run"
            init_run(run_dir, mode="post-only", decision="validation payload test")
            create_grant(
                run_dir, grantor="er2-test-human", scope="write-approved"
            )
            result = (
                await execute_approved_transaction(
                    ApprovedTransactionRequest(
                        backend=_InvalidBackend(),
                        run_dir=str(run_dir),
                        step_id="validate_setup",
                        capability="fluent-write",
                        patch_code="import sys\n",
                        idempotency_key="er2-validation",
                        expected_readback={"solution.methods": "new"},
                    )
                )
            ).payload
        _assert_envelope(self, result)
        self.assertEqual(result["error_code"], "validation_failed")
        self.assertEqual(result["error_class"], "validation")
        self.assertEqual(result["transaction_status"], "aborted_validation")
        self.assertIn("transaction_id", result)
        self.assertIn("validation", result)
        self.assertEqual(result["validation"]["message"], "bad code")

    async def test_recovery_success_payload_fields_are_preserved(self):
        from pyfluent_mcp_compat import tool_recovery

        with tempfile.TemporaryDirectory() as directory:
            transcript = Path(directory) / "run.trn"
            transcript.write_text("iter continuity\n100 1e-4\n", encoding="utf-8")
            fake = {
                "state": "ROLLBACK_AND_TUNE",
                "reason": "bounded_single_variable_trial",
                "attempts_used": 1,
                "human_review_required": False,
            }
            with patch.object(
                tool_recovery, "evaluate_recovery_step", return_value=fake
            ):
                result = await tool_recovery.evaluate_recovery_tool(
                    directory, str(transcript), dry_run=True
                )
        self.assertEqual(result["status"], "ok")
        for key, value in fake.items():
            self.assertEqual(result[key], value)

        denied = await tool_recovery.evaluate_recovery_tool(
            "missing-run", str(Path(directory) / "missing.trn")
        )
        _assert_envelope(self, denied)
        self.assertEqual(denied["error_code"], "input_missing")
        self.assertEqual(denied["error_class"], "precondition")


class OutputSchemaTests(unittest.IsolatedAsyncioTestCase):
    def _envelope(self) -> dict:
        return error_envelope(
            error_code="example",
            message="example",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
            tool="example",
            route=tool_registry.COMPAT_ROUTE,
        )

    async def test_every_fastmcp_output_schema_accepts_the_unified_error(self):
        envelope = self._envelope()
        schema = error_output_schema()
        jsonschema.validate(envelope, schema)
        for server, label in (
            (CompatSolveMCP(), "solve"),
            (create_toolkit_server(), "toolkit"),
        ):
            for tool in await server.list_tools():
                if tool.output_schema is None:
                    continue
                with self.subTest(server=label, tool=tool.name):
                    jsonschema.validate(envelope, tool.output_schema)
                    if tool.output_schema.get("x-fastmcp-wrap-result"):
                        jsonschema.validate(
                            {"result": envelope}, tool.output_schema
                        )

    async def test_constrained_wire_schema_accepts_real_error_payload(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}
        result = await server.call_tool("connect", {"backend_kind": "bogus"})
        payload = _payload(result)
        jsonschema.validate(payload, tools["connect"].output_schema)
        self.assertEqual(payload["error_class"], "precondition")


if __name__ == "__main__":
    unittest.main()

"""ER-1: one Error Evidence Receipt envelope across three real MCP failure paths.

These are actual ``tools/call`` / ``resources/read`` regressions on the
in-process servers: a companion dict error, an upstream ``TypedError`` and a
``not_connected`` result must all surface the same core envelope, while the
legacy ``not_connected`` recovery fields stay available as a projection.
"""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (str(SRC), str(ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from ansys.fluent.mcp.common.models import TypedError  # noqa: E402

from pyfluent_mcp_compat import tool_registry  # noqa: E402
from pyfluent_mcp_compat.error_receipt import (  # noqa: E402
    ENVELOPE_FIELDS,
    ERROR_CLASSES,
    RECOVERY_KINDS,
    SCHEMA_VERSION,
    error_envelope,
    recovery_directive,
)
from pyfluent_mcp_compat.error_receipt_typed import (  # noqa: E402
    ErrorReceipt,
    from_typed_error,
)
from pyfluent_mcp_compat.server import CompatSolveMCP  # noqa: E402
from pyfluent_mcp_compat.toolkit_server import create_toolkit_server  # noqa: E402

CORE = set(ENVELOPE_FIELDS)


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


def _assert_core_envelope(case: unittest.TestCase, payload: dict) -> None:
    case.assertEqual(CORE, CORE & set(payload), sorted(CORE - set(payload)))
    case.assertEqual(payload["schema_version"], SCHEMA_VERSION)
    case.assertEqual(payload["status"], "error")
    case.assertIn(payload["error_class"], ERROR_CLASSES)
    case.assertIsInstance(payload["recovery"], dict)
    case.assertIn(payload["recovery"]["kind"], RECOVERY_KINDS)
    case.assertIsInstance(payload["details"], dict)
    case.assertIn(payload["ephemeral"], (True, False))


class SchemaContractTests(unittest.TestCase):
    def test_finite_classification_and_recovery_sets_are_exact(self):
        self.assertEqual(
            ERROR_CLASSES,
            {
                "precondition",
                "validation",
                "probe",
                "configuration",
                "unavailable",
                "busy",
                "output",
                "integrity",
                "permission",
                "internal",
            },
        )
        self.assertEqual(
            RECOVERY_KINDS,
            {
                "retry",
                "wait",
                "fix_arguments",
                "confirm",
                "reconnect",
                "rollback",
                "escalate_human",
                "none",
            },
        )

    def test_builder_requires_producer_declared_classification(self):
        with self.assertRaises(ValueError):
            error_envelope(
                error_code="anything",
                message="m",
                error_class="unknown",
                recovery=recovery_directive("none"),
            )
        with self.assertRaises(ValueError):
            recovery_directive("backoff")
        built = error_envelope(
            error_code="anything",
            message="m",
            error_class="validation",
            recovery=recovery_directive("none"),
        )
        self.assertEqual(built["error_class"], "validation")
        self.assertEqual(built["recovery"], {"kind": "none"})

    def test_same_error_code_keeps_distinct_producer_classes(self):
        """There is no code-to-class table: the producer's declaration wins."""
        codes = {}
        for declared in ("precondition", "integrity"):
            codes[declared] = error_envelope(
                error_code="private_new_code",
                message="m",
                error_class=declared,
                recovery=recovery_directive("none"),
            )
        self.assertEqual(codes["precondition"]["error_class"], "precondition")
        self.assertEqual(codes["integrity"]["error_class"], "integrity")

    def test_error_receipt_stays_pydantic_compatible(self):
        receipt = ErrorReceipt(
            error_code="permission_denied",
            message="human confirmation required",
            error_class="permission",
            recovery=recovery_directive(
                "confirm", confirm_with={"confirmation": "GRANT"}
            ),
        )
        self.assertIsInstance(receipt, TypedError)
        dumped = receipt.model_dump()
        self.assertEqual(dumped["error_code"], "permission_denied")
        self.assertEqual(dumped["error_class"], "permission")
        envelope = receipt.envelope()
        self.assertEqual(envelope["recovery"]["kind"], "confirm")
        self.assertEqual(envelope["schema_version"], SCHEMA_VERSION)

    def test_typed_error_projection_preserves_upstream_fields(self):
        original = TypedError(
            error_code="permission_denied",
            message="needs signoff",
            details={"gate": "G2"},
        )
        envelope = from_typed_error(
            original,
            error_class="permission",
            recovery=recovery_directive(
                "escalate_human", confirm_with={"confirmation": "APPROVE"}
            ),
            tool="approve_gate",
            route=tool_registry.COMPAT_ROUTE,
        )
        self.assertEqual(envelope["error_code"], "permission_denied")
        self.assertEqual(envelope["details"], {"gate": "G2"})
        self.assertEqual(envelope["error_class"], "permission")
        self.assertEqual(envelope["recovery"]["kind"], "escalate_human")
        self.assertEqual(envelope["tool"], "approve_gate")


class ErrorReceiptWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_companion_dict_path_returns_envelope_on_both_servers(self):
        server = CompatSolveMCP()
        toolkit = create_toolkit_server()

        from_solve = _payload(
            await server.call_tool("cfd_preflight", {"action": "bogus"})
        )
        from_toolkit = _payload(
            await toolkit.call_tool(
                "cfd_preflight", {"action": "bogus", "params": {}}
            )
        )

        _assert_core_envelope(self, from_solve)
        _assert_core_envelope(self, from_toolkit)
        self.assertEqual(from_solve["error_class"], "precondition")
        self.assertEqual(from_solve["recovery"]["kind"], "fix_arguments")
        self.assertEqual(from_solve["tool"], "cfd_preflight")
        self.assertEqual(from_toolkit["tool"], "cfd_preflight")
        self.assertEqual(from_solve["route"], tool_registry.COMPAT_ROUTE)
        self.assertEqual(from_toolkit["route"], tool_registry.TOOLKIT_ROUTE)
        self.assertEqual(
            from_solve["allowed_actions"], from_toolkit["allowed_actions"]
        )

    async def test_typed_error_path_returns_envelope(self):
        server = CompatSolveMCP()
        with patch.dict(
            os.environ,
            {
                "OMP_PYFLUENT_ENABLE_MERGED_CATALOG": "",
                "FLUIDS_MCP_API_OBJECTS_PATH": "",
            },
            clear=False,
        ):
            payload = _payload(
                await server.call_tool("find_api", {"query": "pressure outlet"})
            )

        _assert_core_envelope(self, payload)
        self.assertEqual(payload["error_code"], "backend_unavailable")
        self.assertEqual(payload["error_class"], "unavailable")
        self.assertEqual(payload["recovery"]["kind"], "fix_arguments")
        self.assertEqual(payload["tool"], "find_api")
        self.assertEqual(payload["route"], tool_registry.COMPAT_ROUTE)

    async def test_not_connected_path_returns_envelope_with_recovery_projection(self):
        server = CompatSolveMCP()
        for tool in ("solver_status", "get_monitors"):
            with self.subTest(tool=tool):
                payload = _payload(await server.call_tool(tool, {}))
                _assert_core_envelope(self, payload)
                self.assertEqual(payload["error_code"], "not_connected")
                self.assertEqual(payload["error_class"], "unavailable")
                self.assertEqual(payload["recovery"]["kind"], "reconnect")
                # Legacy automatic-reconnect projection stays intact.
                self.assertIs(payload["retryable"], True)
                self.assertEqual(payload["next_tool"], "connect")
                self.assertIn("next_tool_args", payload)
                self.assertIn("hint", payload)

    async def test_not_connected_resource_returns_envelope(self):
        server = CompatSolveMCP()
        result = await server.read_resource("fluent://session/monitors/tail")
        payload = json.loads(result.contents[0].content)
        _assert_core_envelope(self, payload)
        self.assertEqual(payload["error_code"], "not_connected")
        self.assertEqual(payload["recovery"]["kind"], "reconnect")
        self.assertEqual(payload["monitor_sets"], {})

    async def test_identity_seam_carries_producer_classification_unchanged(self):
        async def producer() -> dict:
            return error_envelope(
                error_code="private_new_code",
                message="producer owned",
                error_class="integrity",
                recovery=recovery_directive("none"),
            )

        wrapped = tool_registry.with_tool_identity(
            producer, tool="example", route=tool_registry.COMPAT_ROUTE
        )
        payload = await wrapped()
        _assert_core_envelope(self, payload)
        self.assertEqual(payload["error_class"], "integrity")
        self.assertEqual(payload["tool"], "example")
        self.assertEqual(payload["route"], tool_registry.COMPAT_ROUTE)


if __name__ == "__main__":
    unittest.main()

"""TS-1: run-context tools keep ``run_dir`` / ``runs_dir`` on the MCP wire.

These are actual ``tools/list`` and ``tools/call`` regressions: the nine
run-context tools must expose their run path as an ordinary wire parameter and
must reach the canonical handler with that value (never a leaf backend object).
No Fluent session is launched; only temporary runs and the default leaf backend
are used.
"""
from __future__ import annotations

import inspect
import json
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (str(SRC), str(ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from ansys.fluent.mcp.common.domain_tools import DomainToolSpec  # noqa: E402
from pyfluent_mcp_compat import tool_registry  # noqa: E402
from pyfluent_mcp_compat.server import CompatSolveMCP  # noqa: E402
from pyfluent_mcp_compat.tools import CompatDomainTool, companion_domain_tools  # noqa: E402

RUN_TOOLS: dict[str, str] = {
    "create_run": "runs_dir",
    "request_permission_grant": "run_dir",
    "approve_gate": "run_dir",
    "revoke_grant": "run_dir",
    "promote_round": "run_dir",
    "evaluate_recovery": "run_dir",
    "list_artifacts": "run_dir",
    "show_artifact": "run_dir",
    "export_artifact": "run_dir",
}

HEALTHY_TRANSCRIPT = """iter continuity x-velocity
""" + "\n".join(
    f"{100 + i} {1e-3 / (i + 1):.3e} 1.0e-05" for i in range(12)
) + "\n"


class InvocationModeTests(unittest.TestCase):
    """Modes are explicit on specs, bindings and registration."""

    def test_specs_declare_all_three_invocation_modes(self):
        mode = tool_registry.InvocationMode
        specs = {spec.name: spec for spec in tool_registry.companion_specs()}
        self.assertTrue(set(RUN_TOOLS) <= set(specs))
        for name in RUN_TOOLS:
            with self.subTest(tool=name):
                self.assertIs(specs[name].invocation_mode, mode.STANDALONE)
        self.assertIs(
            specs["compatibility_report"].invocation_mode, mode.BACKEND_INJECTED
        )
        self.assertIs(
            tool_registry.spec_for("set_workflow_phase").invocation_mode,
            mode.SERVER_FACTORY,
        )

    def test_companion_domain_tools_carry_the_spec_mode(self):
        mode = tool_registry.InvocationMode
        tools = {tool.spec.name: tool for tool in companion_domain_tools()}
        for name in RUN_TOOLS:
            with self.subTest(tool=name):
                self.assertIs(tools[name].invocation_mode, mode.STANDALONE)
        self.assertIs(
            tools["compatibility_report"].invocation_mode, mode.BACKEND_INJECTED
        )

    def test_run_context_first_parameter_is_an_ordinary_wire_param(self):
        for name, path_param in RUN_TOOLS.items():
            with self.subTest(tool=name):
                handler = tool_registry.resolve_handler(name)
                first = next(iter(inspect.signature(handler).parameters))
                self.assertEqual(first, path_param)
                self.assertIs(
                    tool_registry.invocation_mode_for_handler(name, handler),
                    tool_registry.InvocationMode.STANDALONE,
                )

    def test_malformed_handler_ref_fails_closed_with_tool_name(self):
        bad = replace(
            tool_registry.catalog_entry("create_run"),
            name="wire_probe",
            handler_ref="no-separator",
        )
        with patch.dict(tool_registry.CATALOG_BY_NAME, {"wire_probe": bad}):
            with self.assertRaises(ValueError) as caught:
                tool_registry.resolve_handler("wire_probe")
        self.assertIn("wire_probe", str(caught.exception))
        self.assertIn("malformed", str(caught.exception).lower())

    def test_missing_handler_attribute_fails_closed_with_tool_name(self):
        bad = replace(
            tool_registry.catalog_entry("create_run"),
            name="wire_probe",
            handler_ref="tool_control:no_such_handler",
        )
        with patch.dict(tool_registry.CATALOG_BY_NAME, {"wire_probe": bad}):
            with self.assertRaises(AttributeError) as caught:
                tool_registry.resolve_handler("wire_probe")
        self.assertIn("wire_probe", str(caught.exception))
        self.assertIn("no_such_handler", str(caught.exception))

    def test_signature_mode_mismatch_fails_closed_with_tool_name(self):
        handler = tool_registry.resolve_handler("revoke_grant")  # first=run_dir
        with self.assertRaises(ValueError) as caught:
            tool_registry.validate_binding(
                "wire_probe", handler, tool_registry.InvocationMode.BACKEND_INJECTED
            )
        self.assertIn("wire_probe", str(caught.exception))
        self.assertIn("backend-injected", str(caught.exception))

    def test_server_registration_rejects_mismatched_mode(self):
        server = CompatSolveMCP()
        mismatched = CompatDomainTool(
            spec=DomainToolSpec(name="wire_probe", description="mismatch probe"),
            handler=tool_registry.resolve_handler("revoke_grant"),
            invocation_mode=tool_registry.InvocationMode.BACKEND_INJECTED,
        )
        with self.assertRaises(ValueError) as caught:
            server._register_one_domain_tool(mismatched)
        self.assertIn("wire_probe", str(caught.exception))


class RunContextMcpWireTests(unittest.IsolatedAsyncioTestCase):
    """Real MCP handshake and calls for all nine run-context tools."""

    async def call(self, server: CompatSolveMCP, name: str, args: dict) -> dict:
        result = await server.call_tool(name, args)
        return json.loads(result.content[0].text)

    async def test_tools_list_exposes_run_path_parameters(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}
        for name, path_param in RUN_TOOLS.items():
            with self.subTest(tool=name):
                schema = tools[name].parameters
                self.assertIn(path_param, schema["properties"], name)
                self.assertIn(path_param, schema.get("required", []), name)

    async def test_tools_call_reaches_canonical_handlers(self):
        server = CompatSolveMCP()
        with tempfile.TemporaryDirectory() as base:
            base_path = Path(base)

            created = await self.call(
                server,
                "create_run",
                {
                    "runs_dir": base,
                    "case": "case80",
                    "task": "solve",
                    "mode": "resume",
                    "decision": "TS-1 wire test",
                },
            )
            self.assertEqual(created["status"], "ok", created)
            run_dir = Path(created["run_dir"])
            self.assertTrue(run_dir.is_dir())

            granted = await self.call(
                server,
                "request_permission_grant",
                {"run_dir": str(run_dir), "action": "request"},
            )
            self.assertEqual(granted["status"], "pending", granted)

            confirmed = await self.call(
                server,
                "request_permission_grant",
                {
                    "run_dir": str(run_dir),
                    "action": "confirm",
                    "scope": "read-only",
                    "grantor": "Wire Tester",
                    "confirmation": "GRANT",
                },
            )
            self.assertEqual(confirmed["status"], "granted", confirmed)

            gates = json.loads((run_dir / ".evidence" / "gates.json").read_text("utf-8"))
            gate_name = gates["gates"][0]["name"]
            pending_gate = await self.call(
                server,
                "approve_gate",
                {"run_dir": str(run_dir), "gate": gate_name, "action": "request"},
            )
            self.assertEqual(pending_gate["status"], "pending", pending_gate)
            self.assertEqual(pending_gate["gate"], gate_name)

            revoked = await self.call(server, "revoke_grant", {"run_dir": str(run_dir)})
            self.assertEqual(revoked["status"], "revoked", revoked)

            bad_version = await self.call(
                server,
                "promote_round",
                {
                    "run_dir": str(run_dir),
                    "version": "v0",
                    "case_path": "missing.cas.h5",
                    "dat_path": "missing.dat.h5",
                },
            )
            self.assertEqual(bad_version["error_code"], "invalid_version", bad_version)

            listing = await self.call(server, "list_artifacts", {"run_dir": str(run_dir)})
            self.assertIn("artifacts", listing, listing)
            self.assertIsInstance(listing["artifacts"], list)

            shown = await self.call(
                server,
                "show_artifact",
                {"run_dir": str(run_dir), "path": "README.md"},
            )
            self.assertEqual(shown["path"], "README.md", shown)
            self.assertIn("sha256", shown)

            destination = base_path / "exported-README.md"
            exported = await self.call(
                server,
                "export_artifact",
                {
                    "run_dir": str(run_dir),
                    "path": "README.md",
                    "destination": str(destination),
                },
            )
            self.assertEqual(exported["source_sha256"], shown["sha256"], exported)
            self.assertTrue(destination.is_file())

            transcript = base_path / "healthy.trn"
            transcript.write_text(HEALTHY_TRANSCRIPT, encoding="utf-8")
            recovery = await self.call(
                server,
                "evaluate_recovery",
                {
                    "run_dir": str(run_dir),
                    "transcript_path": str(transcript),
                    "dry_run": True,
                },
            )
            self.assertEqual(recovery["status"], "ok", recovery)
            self.assertEqual(recovery["state"], "HEALTHY")


if __name__ == "__main__":
    unittest.main()

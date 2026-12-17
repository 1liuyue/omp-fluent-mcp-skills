"""TS-3 / TS-4: one phase authority, a call-time guard, and one identity wrapper.

The assertions use the real FastMCP ``tools/list`` / ``tools/call`` methods of
both leaves; no private handler or source text is inspected.
"""
from __future__ import annotations

import asyncio
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
for _path in (str(SRC), str(ROOT)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

from pyfluent_mcp_compat import tool_registry  # noqa: E402
from pyfluent_mcp_compat.server import CompatSolveMCP  # noqa: E402
from pyfluent_mcp_compat.toolkit_server import create_toolkit_server  # noqa: E402


def _payload(result) -> dict:
    return json.loads(result.content[0].text)


class SinglePhaseAuthorityTests(unittest.TestCase):
    def test_binding_outputs_one_phase_allowlist(self):
        specs = tool_registry.tool_specs()
        for spec in specs:
            with self.subTest(tool=spec.name):
                self.assertEqual(spec.phases, tool_registry.phases_for(spec.name))
        self.assertFalse(hasattr(tool_registry.catalog_entry("screenshot"), "phases"))
        self.assertFalse(hasattr(tool_registry, "projected_phases"))

    def test_effect_dimensions_are_modelled_separately(self):
        specs = {spec.name: spec for spec in tool_registry.tool_specs()}
        self.assertIn("run_code", tool_registry.fluent_write_tools())
        self.assertNotIn("screenshot", tool_registry.fluent_write_tools())
        self.assertNotIn("simulation_report", tool_registry.fluent_write_tools())
        self.assertIn("screenshot", tool_registry.changes_view_tools())
        self.assertIn("simulation_report", tool_registry.writes_output_tools())
        self.assertIn("set_workflow_phase", tool_registry.session_control_tools())
        self.assertNotIn("set_workflow_phase", tool_registry.fluent_write_tools())
        self.assertIs(specs["screenshot"].fluent_write, False)
        self.assertIs(specs["screenshot"].changes_view, True)
        self.assertIs(specs["simulation_report"].writes_output, True)

    def test_compound_actions_disclose_action_level_writes(self):
        effects = {
            name: set(tool_registry.side_effects_for(name))
            for name in ("cfd_preflight", "cfd_audit_run", "cfd_audit_figure")
        }
        self.assertIn("run-bundle-writes-derived-json", effects["cfd_preflight"])
        self.assertIn("distill-pitfall-writes-pitfalls-catalog", effects["cfd_audit_run"])
        self.assertIn("validate-vs-field-optional-writes-plot", effects["cfd_audit_run"])
        self.assertIn(
            "compose-publication-figure-writes-out-dir", effects["cfd_audit_figure"]
        )


class PhaseGuardWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_hidden_tool_is_rejected_by_tools_call(self):
        server = CompatSolveMCP()
        self.assertEqual(_payload(await server.call_tool("set_workflow_phase", {"phase": "post"}))["phase"], "post")
        self.assertNotIn(
            "run_code", {tool.name for tool in await server.list_tools()}
        )
        rejected = await server.call_tool("run_code", {"code": "print(1)"})
        self.assertTrue(rejected.is_error)
        body = _payload(rejected)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error_code"], "phase_tool_hidden")
        self.assertEqual(body["tool"], "run_code")
        self.assertEqual(body["route"], tool_registry.COMPAT_ROUTE)

        allowed = await server.call_tool(
            "compute_flux_balance", {"surface_flows": {"inlet": 1.0}}
        )
        self.assertFalse(allowed.is_error)
        self.assertEqual(_payload(allowed)["status"], "ok")

    async def test_profile_hidden_tool_is_rejected_by_tools_call(self):
        server = CompatSolveMCP(policy="standard", tool_profile="core")
        visible = {tool.name for tool in await server.list_tools()}
        self.assertNotIn("set_workflow_phase", visible)
        rejected = await server.call_tool("set_workflow_phase", {"phase": "post"})
        self.assertTrue(rejected.is_error)
        body = _payload(rejected)
        self.assertEqual(body["status"], "error")
        self.assertEqual(body["error_code"], "profile_tool_hidden")
        self.assertEqual(body["tool"], "set_workflow_phase")
        self.assertEqual(body["route"], tool_registry.COMPAT_ROUTE)
        self.assertEqual(body["policy_mode"], "standard")
        self.assertEqual(body["tool_profile"], "core")
        allowed = await server.call_tool(
            "compute_flux_balance", {"surface_flows": {"inlet": 1.0}}
        )
        self.assertFalse(allowed.is_error)

    async def test_post_and_audit_keep_view_and_report_tools(self):
        server = CompatSolveMCP()
        for phase in ("post", "audit"):
            with self.subTest(phase=phase):
                await server.call_tool("set_workflow_phase", {"phase": phase})
                visible = {tool.name for tool in await server.list_tools()}
                self.assertIn("screenshot", visible)
                self.assertIn("simulation_report", visible)
                self.assertNotIn("run_code", visible)
                self.assertNotIn("apply_cfd_transaction", visible)

    async def test_capability_inventory_comes_from_the_binding_view(self):
        server = CompatSolveMCP()
        inventory = {item.name: item for item in server.backend._tool_inventory}
        specs = {spec.name: spec for spec in tool_registry.capability_specs()}
        self.assertEqual(set(inventory), set(specs))
        self.assertIn("Side effects:", inventory["cfd_audit_run"].description)
        self.assertIn(
            "distill-pitfall-writes-pitfalls-catalog",
            inventory["cfd_audit_run"].description,
        )
        offline = tool_registry.offline_tool_names()
        for name, spec in specs.items():
            self.assertEqual(
                inventory[name].requires_connection, name not in offline, name
            )


class IdentityWrapperWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_three_registration_paths_stamp_identity(self):
        server = CompatSolveMCP()
        toolkit = create_toolkit_server()

        companion = _payload(await server.call_tool("compatibility_report", {}))
        self.assertEqual(companion["tool"], "compatibility_report")
        self.assertEqual(companion["route"], tool_registry.COMPAT_ROUTE)

        closure = _payload(await server.call_tool("set_workflow_phase", {"phase": "all"}))
        self.assertEqual(closure["tool"], "set_workflow_phase")
        self.assertEqual(closure["route"], tool_registry.COMPAT_ROUTE)

        toolkit_result = _payload(
            await toolkit.call_tool(
                "distill_pitfall",
                {
                    "title": "identity",
                    "symptom": "drift",
                    "root_cause": "missing wrapper",
                    "fix": "shared wrapper",
                    "dry_run": True,
                },
            )
        )
        self.assertEqual(toolkit_result["tool"], "distill_pitfall")
        self.assertEqual(toolkit_result["route"], tool_registry.TOOLKIT_ROUTE)

    async def test_override_and_server_failure_stamp_identity(self):
        server = CompatSolveMCP()
        body = _payload(
            await server.call_tool("simulation_report", {"action": "bogus"})
        )
        self.assertEqual(body["tool"], "simulation_report")
        self.assertEqual(body["route"], tool_registry.COMPAT_ROUTE)

        closure = _payload(
            await server.call_tool("set_workflow_phase", {"phase": "bogus"})
        )
        self.assertEqual(closure["status"], "error")
        self.assertEqual(closure["tool"], "set_workflow_phase")
        self.assertEqual(closure["route"], tool_registry.COMPAT_ROUTE)

    async def test_cross_surface_failure_differs_only_by_transport_context(self):
        server = CompatSolveMCP()
        toolkit = create_toolkit_server()
        from_solve = _payload(await server.call_tool("cfd_preflight", {"action": "bogus"}))
        from_toolkit = _payload(
            await toolkit.call_tool("cfd_preflight", {"action": "bogus", "params": {}})
        )
        shared = ("status", "error_code", "message", "allowed_actions", "tool")
        for key in shared:
            self.assertEqual(from_solve[key], from_toolkit[key], key)
        self.assertEqual(from_solve["route"], tool_registry.COMPAT_ROUTE)
        self.assertEqual(from_toolkit["route"], tool_registry.TOOLKIT_ROUTE)

    def test_producer_error_semantics_are_consumed_unchanged(self):
        producer = {
            "status": "error",
            "error_code": "private_new_code",
            "error_class": "integrity",
            "recovery": {"route": "rerun-with-clean-input"},
        }

        async def failing():
            return dict(producer)

        wrapped = tool_registry.with_tool_identity(
            failing, tool="example", route=tool_registry.COMPAT_ROUTE
        )
        result = asyncio.run(wrapped())
        self.assertEqual(result["error_class"], "integrity")
        self.assertEqual(result["recovery"], {"route": "rerun-with-clean-input"})
        self.assertEqual(result["tool"], "example")
        self.assertEqual(result["route"], tool_registry.COMPAT_ROUTE)
        self.assertNotIn("_ERROR_CLASS", vars(sys.modules["pyfluent_mcp_compat.tools"]))


if __name__ == "__main__":
    unittest.main()

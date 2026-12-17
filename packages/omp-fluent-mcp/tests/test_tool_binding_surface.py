"""TS-2: toolkit and server closures share one canonical binding surface.

The assertions here use actual MCP ``tools/list`` / ``tools/call`` for both
leaves. They verify parameter semantics, descriptions, annotations and
connection requirements derived from :mod:`pyfluent_mcp_compat.tool_registry`,
plus fail-closed startup behavior and the zero-Fluent toolkit import contract.
"""
from __future__ import annotations

import inspect
import json
import os
import subprocess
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

from ansys.fluent.mcp.common.domain_tools import DomainTool, DomainToolSpec  # noqa: E402
from pyfluent_mcp_compat import tool_registry  # noqa: E402
from pyfluent_mcp_compat.server import CompatSolveMCP  # noqa: E402
from pyfluent_mcp_compat.toolkit_server import (  # noqa: E402
    TOOLKIT_EXPOSED,
    _toolkit_tool,
    create_toolkit_server,
)

OVERRIDE_NAMES = ("find_api", "find_named_object", "summarize_setup", "simulation_report")
SERVER_FACTORY_NAMES = ("set_workflow_phase", "apply_cfd_transaction")


def _hints(annotations) -> dict[str, bool | None]:
    if isinstance(annotations, dict):
        return {key: annotations.get(key) for key in ("readOnlyHint", "destructiveHint", "idempotentHint")}
    return {
        "readOnlyHint": annotations.read_only_hint,
        "destructiveHint": annotations.destructive_hint,
        "idempotentHint": annotations.idempotent_hint,
    }


def _canonical_params(name: str) -> list[inspect.Parameter]:
    handler = tool_registry.resolve_handler(name)
    mode = tool_registry.invocation_mode_for_handler(name, handler)
    return [
        param
        for param in inspect.signature(handler).parameters.values()
        if not (
            param.name == "backend"
            and mode is tool_registry.InvocationMode.BACKEND_INJECTED
        )
    ]


def _assert_wire_params(case: unittest.TestCase, name: str, tool) -> None:
    expected = {param.name for param in _canonical_params(name)}
    required = {
        param.name
        for param in _canonical_params(name)
        if param.default is inspect.Parameter.empty
    }
    schema = tool.parameters
    case.assertEqual(set(schema.get("properties", {})), expected, name)
    case.assertEqual(set(schema.get("required", [])), required, name)


class CanonicalSurfaceTests(unittest.IsolatedAsyncioTestCase):
    """Real tools/list from both leaves agree with the canonical binding view."""

    async def test_toolkit_and_solve_descriptions_and_parameters_are_canonical(self):
        solve = CompatSolveMCP()
        toolkit = create_toolkit_server()
        solve_tools = {tool.name: tool for tool in await solve.list_tools()}
        toolkit_tools = {tool.name: tool for tool in await toolkit.list_tools()}
        self.assertEqual(set(toolkit_tools), set(TOOLKIT_EXPOSED))

        for name, tool in toolkit_tools.items():
            with self.subTest(tool=name):
                spec = tool_registry.spec_for(name)
                self.assertEqual(tool.description, spec.description)
                self.assertEqual(_hints(tool.annotations), spec.annotation_profile)
                _assert_wire_params(self, name, tool)
                if name in solve_tools:
                    self.assertEqual(solve_tools[name].description, spec.description)
                    self.assertEqual(_hints(solve_tools[name].annotations), spec.annotation_profile)
                    _assert_wire_params(self, name, solve_tools[name])

    async def test_server_factories_and_local_overrides_use_the_catalog(self):
        server = CompatSolveMCP()
        tools = {tool.name: tool for tool in await server.list_tools()}
        for name in (*SERVER_FACTORY_NAMES, *OVERRIDE_NAMES):
            with self.subTest(tool=name):
                spec = tool_registry.spec_for(name)
                entry = tool_registry.catalog_entry(name)
                self.assertIs(spec.invocation_mode, tool_registry.InvocationMode.SERVER_FACTORY)
                self.assertIs(spec.binding_kind, tool_registry.BindingKind.FACTORY)
                self.assertEqual(spec.description, entry.description)
                self.assertTrue(spec.description)
                self.assertEqual(tools[name].description, entry.description)

    async def test_capability_connection_requirement_comes_from_bindings(self):
        CompatSolveMCP()
        offline = tool_registry.offline_tool_names()
        self.assertIn("find_api", offline)
        self.assertIn("set_workflow_phase", offline)
        self.assertNotIn("summarize_setup", offline)
        self.assertNotIn("apply_cfd_transaction", offline)
        for name in TOOLKIT_EXPOSED:
            self.assertIn(name, offline)

    async def test_shared_tool_call_reaches_the_same_canonical_handler(self):
        solve = CompatSolveMCP()
        toolkit = create_toolkit_server()
        with tempfile.TemporaryDirectory() as base:
            created = await toolkit.call_tool(
                "create_run",
                {
                    "runs_dir": base,
                    "case": "case80",
                    "task": "binding",
                    "mode": "resume",
                    "decision": "TS-2 parity",
                },
            )
            payload = json.loads(created.content[0].text)
            self.assertEqual(payload["status"], "ok", payload)
            run_dir = payload["run_dir"]
            from_toolkit = json.loads(
                (await toolkit.call_tool("list_artifacts", {"run_dir": run_dir})).content[0].text
            )
            from_solve = json.loads(
                (await solve.call_tool("list_artifacts", {"run_dir": run_dir})).content[0].text
            )
            self.assertIn("artifacts", from_toolkit, from_toolkit)
            self.assertIn("artifacts", from_solve, from_solve)
            self.assertEqual(from_toolkit["artifacts"], from_solve["artifacts"])

    async def test_toolkit_call_uses_canonical_parameters(self):
        toolkit = create_toolkit_server()
        result = await toolkit.call_tool(
            "distill_pitfall",
            {
                "title": "TS-2 binding",
                "symptom": "drift",
                "root_cause": "duplicate wrapper",
                "fix": "canonical binding",
                "dry_run": True,
            },
        )
        payload = json.loads(result.content[0].text)
        self.assertEqual(payload["status"], "ok", payload)
        self.assertEqual(payload["action"], "preview")

    async def test_server_closure_call_uses_catalog_description(self):
        server = CompatSolveMCP()
        result = await server.call_tool("set_workflow_phase", {"phase": "all"})
        payload = json.loads(result.content[0].text)
        self.assertEqual(payload["status"], "ok", payload)
        self.assertEqual(payload["phase"], "all")


class OverrideProvenanceTests(unittest.TestCase):
    def test_local_overrides_declare_explicit_provenance(self):
        provenance = dict((name, (upstream, kind)) for name, upstream, kind in tool_registry.local_overrides())
        for name in OVERRIDE_NAMES:
            with self.subTest(tool=name):
                self.assertEqual(provenance[name], (name, "override"))
                entry = tool_registry.catalog_entry(name)
                self.assertEqual(entry.kind, "override")
                self.assertEqual(entry.override_of, name)
        self.assertEqual(provenance["compare_files"], ("compare_files", "companion"))
        self.assertEqual(provenance["describe_path"], ("describe_path", "upstream"))
        self.assertEqual(provenance["list_fields"], ("list_fields", "upstream"))


class FailClosedBindingTests(unittest.TestCase):
    def _fake_handler_ref(self, name: str, handler):
        real = tool_registry._import_handler_ref

        def resolve(handler_ref: str, *, tool: str):
            if tool == name:
                return handler
            return real(handler_ref, tool=tool)

        return patch.object(tool_registry, "_import_handler_ref", side_effect=resolve)

    def test_duplicate_toolkit_registration_fails_closed_with_tool_name(self):
        with self.assertRaises(RuntimeError) as caught:
            _toolkit_tool(object(), "distill_pitfall", {"distill_pitfall"})
        self.assertIn("distill_pitfall", str(caught.exception))
        self.assertIn("duplicate", str(caught.exception).lower())

    def test_uncatalogued_toolkit_tool_fails_closed_with_tool_name(self):
        with patch("pyfluent_mcp_compat.toolkit_server.TOOLKIT_EXPOSED", TOOLKIT_EXPOSED | {"ghost_tool"}):
            with self.assertRaises(LookupError) as caught:
                create_toolkit_server()
        self.assertIn("ghost_tool", str(caught.exception))

    def test_missing_toolkit_tool_fails_closed_with_tool_name(self):
        missing = "distill_pitfall"
        with patch(
            "pyfluent_mcp_compat.toolkit_server.TOOLKIT_EXPOSED",
            frozenset(TOOLKIT_EXPOSED - {missing}),
        ):
            with self.assertRaises(RuntimeError) as caught:
                create_toolkit_server()
        self.assertIn(missing, str(caught.exception))

    def test_malformed_handler_ref_fails_closed_with_tool_name(self):
        entry = replace(tool_registry.catalog_entry("distill_pitfall"), handler_ref="bad-ref")
        with patch.dict(tool_registry.CATALOG_BY_NAME, {"distill_pitfall": entry}):
            with self.assertRaises(ValueError) as caught:
                create_toolkit_server()
        self.assertIn("distill_pitfall", str(caught.exception))
        self.assertIn("malformed", str(caught.exception).lower())

    def test_signature_mismatch_fails_closed_with_tool_name(self):
        with self._fake_handler_ref("distill_pitfall", lambda **kwargs: None):
            with self.assertRaises(ValueError) as caught:
                create_toolkit_server()
        self.assertIn("distill_pitfall", str(caught.exception))
        self.assertIn("signature mismatch", str(caught.exception).lower())

    def test_factory_binding_fails_closed_with_tool_name(self):
        with self._fake_handler_ref("find_api", "not-a-factory"):
            with self.assertRaises(TypeError) as caught:
                tool_registry.bind_factory("find_api", object())
        self.assertIn("find_api", str(caught.exception))

    def test_duplicate_server_factory_registration_fails_closed(self):
        server = CompatSolveMCP()
        with self.assertRaises(ValueError) as caught:
            server._register_server_binding("set_workflow_phase")
        self.assertIn("set_workflow_phase", str(caught.exception))
        self.assertIn("duplicate", str(caught.exception).lower())

    def test_uncatalogued_domain_tool_fails_closed_with_tool_name(self):
        server = CompatSolveMCP()
        ghost = DomainTool(
            spec=DomainToolSpec(name="ghost_tool", description="not catalogued"),
            handler=lambda backend: {},
        )
        with self.assertRaises(ValueError) as caught:
            server._register_one_domain_tool(ghost)
        self.assertIn("ghost_tool", str(caught.exception))


class ZeroFluentToolkitTests(unittest.TestCase):
    SCRIPT = """
import sys
import pyfluent_mcp_compat.toolkit_server as toolkit_server
server = toolkit_server.create_toolkit_server()
forbidden = sorted(
    name for name in sys.modules
    if name == "ansys.fluent.core" or name.startswith("ansys.fluent.mcp")
)
print(len(toolkit_server.TOOLKIT_EXPOSED), forbidden)
assert len(toolkit_server.TOOLKIT_EXPOSED) == 19
assert not forbidden, forbidden
"""

    def test_toolkit_server_creation_imports_without_ansys_fluent(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(SRC), str(ROOT), env.get("PYTHONPATH", "")]
        ).strip(os.pathsep)
        completed = subprocess.run(
            [sys.executable, "-c", self.SCRIPT],
            cwd=str(ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(
            completed.returncode,
            0,
            f"stdout={completed.stdout}\nstderr={completed.stderr}",
        )
        self.assertIn("19 []", completed.stdout)


if __name__ == "__main__":
    unittest.main()

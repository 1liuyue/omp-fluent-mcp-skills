"""AR4 (M10-M13): one tool-description module for the whole MCP surface.

Every view of the tool surface — ``tools.py`` registration, ``annotations.py``
hints, ``tool_workflow.py`` phase policy, the zero-Fluent ``toolkit_server.py``
exposure list, ``expected-tools.json`` and ``tool-dependency-graph.json`` — must
be derived from :mod:`pyfluent_mcp_compat._tool_catalog` and agree with it.
"""
from __future__ import annotations

import ast
import asyncio
import functools
import json
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from check_architecture_contracts import check_package_names  # noqa: E402

PACKAGE_SRC = ROOT / "packages" / "omp-fluent-mcp" / "src"
PACKAGE_DIR = PACKAGE_SRC / "pyfluent_mcp_compat"
EXPECTED_TOOLS = ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "expected-tools.json"
DEPENDENCY_GRAPH = ROOT / "docs" / "operations" / "tool-dependency-graph.json"

WRITE_TOKEN_RE = re.compile(r"^(optional-)?writes?-")
KEBAB_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def _hints(annotations) -> dict:
    if isinstance(annotations, dict):
        return {
            "readOnlyHint": annotations.get("readOnlyHint"),
            "destructiveHint": annotations.get("destructiveHint"),
            "idempotentHint": annotations.get("idempotentHint"),
        }
    return {
        "readOnlyHint": annotations.read_only_hint,
        "destructiveHint": annotations.destructive_hint,
        "idempotentHint": annotations.idempotent_hint,
    }


def _module_level_tool_name_tables(path: Path, known: set[str]) -> list[list[str]]:
    """Return module-level dict/set/list literals that enumerate known tool names."""
    tables: list[list[str]] = []
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
            continue
        value = node.value
        if not isinstance(value, (ast.Dict, ast.Set, ast.List, ast.Tuple)):
            continue
        elements = value.keys if isinstance(value, ast.Dict) else value.elts
        hits = sorted(
            element.value
            for element in elements
            if isinstance(element, ast.Constant) and isinstance(element.value, str) and element.value in known
        )
        if hits:
            tables.append(hits)
    return tables


@functools.lru_cache(maxsize=1)
def _catalog() -> tuple:
    return _registry().catalog_entries()


@functools.lru_cache(maxsize=1)
def _registry():
    from pyfluent_mcp_compat import tool_registry

    return tool_registry


@functools.lru_cache(maxsize=1)
def _registered_tools() -> dict:
    from pyfluent_mcp_compat.tools import companion_domain_tools

    return {tool.spec.name: tool for tool in companion_domain_tools()}


@functools.lru_cache(maxsize=1)
def _live_server_tools() -> dict:
    from pyfluent_mcp_compat.server import CompatSolveMCP

    server = CompatSolveMCP()
    return {tool.name: tool for tool in asyncio.run(server.list_tools())}


@functools.lru_cache(maxsize=1)
def _toolkit_tool_names() -> frozenset[str]:
    from pyfluent_mcp_compat.toolkit_server import create_toolkit_server

    server = create_toolkit_server()
    return frozenset(tool.name for tool in asyncio.run(server.list_tools()))


class WriteToolAnnotationTests(unittest.TestCase):
    """M10: declared hints match real ``run_dir`` write behavior."""

    CORRECTED = ("audit_yplus_distribution", "compute_gci_sensitivity")

    def test_M10_audit_yplus_distribution_and_compute_gci_sensitivity_are_write_tools(self):
        from pyfluent_mcp_compat.annotations import COMPANION_TOOL_ANNOTATIONS

        live = _live_server_tools()
        for name in self.CORRECTED:
            with self.subTest(tool=name):
                entry = _registry().catalog_entry(name)
                self.assertEqual(entry.annotation_profile, "WRITES_OUTPUT")
                self.assertIn("optional-writes-derived-json", entry.side_effects)
                hints = COMPANION_TOOL_ANNOTATIONS[name]
                self.assertIs(hints["readOnlyHint"], False)
                self.assertIs(hints["destructiveHint"], True)
                self.assertEqual(_hints(live[name].annotations), hints)

    def test_M10_every_write_declaring_companion_tool_is_not_read_only(self):
        from pyfluent_mcp_compat.annotations import COMPANION_TOOL_ANNOTATIONS

        live = _live_server_tools()
        declared_writes = [
            entry.name
            for entry in _catalog()
            if entry.kind == "companion" and any(WRITE_TOKEN_RE.match(token) for token in entry.side_effects)
        ]
        self.assertIn("audit_yplus_distribution", declared_writes)
        self.assertIn("compute_gci_sensitivity", declared_writes)
        for name in declared_writes:
            with self.subTest(tool=name):
                hints = COMPANION_TOOL_ANNOTATIONS[name]
                self.assertIs(hints["readOnlyHint"], False)
                self.assertIs(_hints(live[name].annotations)["readOnlyHint"], False)
        # Tools that create caller-visible output files are additionally destructive.
        for name in ("audit_yplus_distribution", "compute_gci_sensitivity"):
            self.assertIs(COMPANION_TOOL_ANNOTATIONS[name]["destructiveHint"], True)
        for entry in _catalog():
            if entry.kind != "companion" or not any(token.startswith("writes-out") for token in entry.side_effects):
                continue
            with self.subTest(tool=entry.name):
                self.assertIs(COMPANION_TOOL_ANNOTATIONS[entry.name]["destructiveHint"], True)

    def test_M10_tools_without_side_effects_stay_read_only(self):
        from pyfluent_mcp_compat.annotations import COMPANION_TOOL_ANNOTATIONS

        for entry in _catalog():
            if entry.kind != "companion" or entry.side_effects != ("none",):
                continue
            with self.subTest(tool=entry.name):
                self.assertIs(COMPANION_TOOL_ANNOTATIONS[entry.name]["readOnlyHint"], True)


class SideEffectSingleSourceTests(unittest.TestCase):
    """M11: no orphan hand-written side-effect table; hints follow declared effects."""

    def test_M11_side_effects_are_derived_from_the_catalog_only(self):
        from pyfluent_mcp_compat import annotations as annotations_module

        self.assertFalse(
            hasattr(annotations_module, "COMPANION_TOOL_SIDE_EFFECTS"),
            "the zero-consumer COMPANION_TOOL_SIDE_EFFECTS table must stay deleted",
        )
        derived = _registry().companion_side_effects()
        self.assertEqual(list(derived), list(_registry().companion_names()))
        for name, effects in derived.items():
            with self.subTest(tool=name):
                self.assertIsInstance(effects, tuple)
                self.assertEqual(effects, _registry().catalog_entry(name).side_effects)
                self.assertEqual(effects, _registry().side_effects_for(name))
                for token in effects:
                    self.assertRegex(token, KEBAB_RE)

    def test_M11_no_side_effect_table_literal_survives_anywhere_in_the_package(self):
        self.assertEqual(check_package_names(PACKAGE_DIR), [])

    def test_M11_declared_write_effects_are_disclosed_in_the_description(self):
        for entry in _catalog():
            if entry.kind != "companion":
                continue
            if not any(WRITE_TOKEN_RE.match(token) for token in entry.side_effects):
                continue
            with self.subTest(tool=entry.name):
                self.assertIn("write", entry.description.lower())

    def test_M11_registration_uses_the_catalog_descriptions_verbatim(self):
        tools = _registered_tools()
        self.assertEqual(set(tools), set(_registry().companion_names()))
        for name, tool in tools.items():
            with self.subTest(tool=name):
                entry = _registry().catalog_entry(name)
                spec = _registry().spec_for(name)
                self.assertEqual(tool.spec.description, entry.description)
                self.assertEqual(spec.description, entry.description)
                self.assertEqual(spec.side_effects, entry.side_effects)
                self.assertEqual(tool.requires_live_session, spec.requires_live_session)


class FluentFreeToolkitImportTests(unittest.TestCase):
    """M12: the zero-Fluent toolkit server never imports the Fluent stack."""

    SCRIPT = """
import json
import sys
import time

started = time.perf_counter()
import pyfluent_mcp_compat.toolkit_server as toolkit_server

elapsed = time.perf_counter() - started
forbidden = sorted(
    name for name in sys.modules
    if name == "ansys.fluent.core" or name.startswith("ansys.fluent.mcp")
)
print(json.dumps({
    "elapsed_s": elapsed,
    "forbidden": forbidden,
    "exposed": sorted(toolkit_server.TOOLKIT_EXPOSED),
}))
assert not forbidden, forbidden
assert toolkit_server.TOOLKIT_EXPOSED
"""

    def test_M12_toolkit_server_imports_without_ansys_fluent(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = os.pathsep.join(
            [str(PACKAGE_SRC), str(ROOT), env.get("PYTHONPATH", "")]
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
        report = json.loads(completed.stdout.strip().splitlines()[-1])
        self.assertEqual(report["forbidden"], [])
        self.assertLess(report["elapsed_s"], 10.0, "toolkit import must stay lightweight")
        self.assertEqual(set(report["exposed"]), set(_registry().toolkit_exposed_names()))


class CrossViewCoverageTests(unittest.TestCase):
    """M13: every view of the tool surface covers exactly the catalog."""

    def test_M13_catalog_covers_expected_tools_and_dependency_graph(self):
        expected = set(json.loads(EXPECTED_TOOLS.read_text(encoding="utf-8"))["tool_names"])
        graph = json.loads(DEPENDENCY_GRAPH.read_text(encoding="utf-8"))
        graph_names = set(graph["mcp_tools"])

        registered_surface = set(_registry().names()) - set(_registry().names("toolkit"))
        self.assertEqual(registered_surface, expected)
        self.assertEqual(graph_names, expected)
        self.assertEqual(len({entry.name for entry in _catalog()}), len(_catalog()))

    def test_M13_companion_views_agree_with_the_catalog(self):
        from pyfluent_mcp_compat.annotations import COMPANION_TOOL_ANNOTATIONS, SERVER_TOOL_ANNOTATIONS

        companion_names = list(_registry().companion_names())
        self.assertEqual(list(_registered_tools()), companion_names)
        self.assertEqual(list(COMPANION_TOOL_ANNOTATIONS), companion_names)
        self.assertEqual(list(SERVER_TOOL_ANNOTATIONS), list(_registry().server_names()))
        self.assertEqual(
            set(COMPANION_TOOL_ANNOTATIONS) | set(SERVER_TOOL_ANNOTATIONS),
            set(_registry().names("companion")) | set(_registry().names("server")),
        )
        live = _live_server_tools()
        for name in companion_names:
            with self.subTest(tool=name):
                self.assertIn(name, live)
                self.assertEqual(_hints(live[name].annotations), COMPANION_TOOL_ANNOTATIONS[name])

    def test_M13_workflow_phases_and_mutating_set_are_derived(self):
        from pyfluent_mcp_compat.tool_workflow import MUTATING_SOLVER_TOOLS, WORKFLOW_PHASES

        self.assertEqual(WORKFLOW_PHASES, _registry().workflow_phases())
        self.assertEqual(MUTATING_SOLVER_TOOLS, _registry().mutating_solver_tools())
        self.assertIsNone(WORKFLOW_PHASES["all"])
        known = {entry.name for entry in _catalog()}
        for phase, allowlist in WORKFLOW_PHASES.items():
            if allowlist is None:
                continue
            with self.subTest(phase=phase):
                self.assertTrue(allowlist)
                self.assertEqual(allowlist - known, set())
        for phase in ("frame", "post", "audit"):
            with self.subTest(read_only_phase=phase):
                self.assertEqual(WORKFLOW_PHASES[phase] & MUTATING_SOLVER_TOOLS, set())
        self.assertTrue(MUTATING_SOLVER_TOOLS <= known)

    def test_M13_no_module_level_hand_written_tool_table_survives(self):
        owned = set(_registry().names("companion")) | set(_registry().names("server"))
        for module in (
            "annotations.py",
            "tool_registry.py",
            "tool_workflow.py",
            "tools.py",
            "toolkit_server.py",
        ):
            with self.subTest(module=module):
                offenders = _module_level_tool_name_tables(PACKAGE_DIR / module, owned)
                self.assertEqual(offenders, [], f"{module} still hand-writes a tool table")

    def test_M13_toolkit_registration_fails_closed_for_an_uncatalogued_tool(self):
        from pyfluent_mcp_compat import toolkit_server

        registered: set[str] = set()

        class _UnusedMCP:
            def tool(self, name):  # pragma: no cover - must never be reached
                raise AssertionError(f"registered uncatalogued tool {name}")

        with self.assertRaises(RuntimeError):
            toolkit_server._toolkit_tool(_UnusedMCP(), "run_code", registered)
        self.assertEqual(registered, set())

    def test_M13_toolkit_exposure_matches_the_catalog_and_expected_surface(self):
        expected = set(json.loads(EXPECTED_TOOLS.read_text(encoding="utf-8"))["tool_names"])
        exposed = _registry().toolkit_exposed_names()
        self.assertEqual(_toolkit_tool_names(), set(exposed))
        self.assertEqual(exposed - expected, {"inspect_case_fast", "distill_pitfall", "compose_publication_figure"})
        self.assertTrue(exposed & expected)


if __name__ == "__main__":
    unittest.main()

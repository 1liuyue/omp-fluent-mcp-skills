"""Single-source-of-truth tool surface sync & 4-way consistency checker (--sync | --check)."""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS_PATH = ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "expected-tools.json"
DEP_GRAPH_PATH = ROOT / "docs" / "architecture" / "tool-dependency-graph.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _has_oneof(obj: Any) -> bool:
    if isinstance(obj, dict):
        if "oneOf" in obj or "anyOf" in obj:
            return True
        return any(_has_oneof(v) for v in obj.values())
    if isinstance(obj, list):
        return any(_has_oneof(v) for v in obj)
    return False


def build_derived_artifacts() -> tuple[dict[str, Any], dict[str, Any]]:
    from pyfluent_mcp_compat.catalog import TOOL_CATALOG

    expected_tools = {
        "schema_version": 1,
        "source": "src/pyfluent_mcp_compat/catalog.py",
        "tool_count": len(TOOL_CATALOG),
        "tools": [spec.to_expected_entry() for spec in TOOL_CATALOG],
    }

    dep_graph = {
        "schema_version": 1,
        "source": "src/pyfluent_mcp_compat/catalog.py",
        "tool_count": len(TOOL_CATALOG),
        "nodes": [
            {
                "name": spec.name,
                "layer": spec.layer,
                "access": spec.access,
                "depends_on": list(spec.depends_on),
                "side_effects": list(spec.side_effects),
            }
            for spec in TOOL_CATALOG
        ],
    }
    return expected_tools, dep_graph


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync or check the 29-tool MCP surface contract.")
    parser.add_argument("--sync", action="store_true", help="Regenerate expected-tools.json and tool-dependency-graph.json.")
    args = parser.parse_args(argv)

    from pyfluent_mcp_compat.catalog import TOOL_CATALOG
    from pyfluent_mcp_compat.server import OmpMcpServer

    expected_tools, dep_graph = build_derived_artifacts()
    if args.sync:
        _atomic_write_json(EXPECTED_TOOLS_PATH, expected_tools)
        _atomic_write_json(DEP_GRAPH_PATH, dep_graph)
        print(
            json.dumps(
                {
                    "status": "SYNCED",
                    "tool_count": len(TOOL_CATALOG),
                    "expected_tools": EXPECTED_TOOLS_PATH.relative_to(ROOT).as_posix(),
                    "dependency_graph": DEP_GRAPH_PATH.relative_to(ROOT).as_posix(),
                },
                indent=2,
            )
        )
        return 0

    violations: list[dict[str, str]] = []

    # 1. Exactly 29 flat, 100% annotation-pure tools
    if len(TOOL_CATALOG) != 29:
        violations.append({"rule": "T1_tool_count", "detail": f"Expected 29 tools, got {len(TOOL_CATALOG)}"})

    seen_names: set[str] = set()
    for spec in TOOL_CATALOG:
        if spec.name in seen_names:
            violations.append({"rule": "T2_unique_name", "detail": f"Duplicate tool name: {spec.name}"})
        seen_names.add(spec.name)
        if spec.access == "R" and (not spec.read_only_hint or spec.destructive_hint):
            violations.append({"rule": "T3_pure_annotations", "detail": f"Read tool {spec.name} must have readOnlyHint=True, destructiveHint=False"})
        if spec.access == "D" and (spec.read_only_hint or not spec.destructive_hint):
            violations.append({"rule": "T3_pure_annotations", "detail": f"Delete tool {spec.name} must have readOnlyHint=False, destructiveHint=True"})
        if spec.access in {"W", "A", "C"} and (spec.read_only_hint or spec.destructive_hint):
            violations.append({"rule": "T3_pure_annotations", "detail": f"Tool {spec.name} ({spec.access}) must have readOnlyHint=False, destructiveHint=False"})
        if _has_oneof(spec.parameters):
            violations.append({"rule": "T4_flat_schema", "detail": f"Tool {spec.name} uses forbidden oneOf/anyOf union"})

    for spec in TOOL_CATALOG:
        for dep in spec.depends_on:
            if dep not in seen_names:
                violations.append({"rule": "T4b_dangling_dependency", "detail": f"Tool {spec.name} depends on unknown tool {dep!r}"})

    # 2. Check derived files match catalog.py exactly
    for label, path, expected_obj in (
        ("expected-tools.json", EXPECTED_TOOLS_PATH, expected_tools),
        ("tool-dependency-graph.json", DEP_GRAPH_PATH, dep_graph),
    ):
        if not path.is_file():
            violations.append({"rule": "T5_derived_missing", "detail": f"Missing {label}; run --sync"})
        else:
            actual = json.loads(path.read_text(encoding="utf-8"))
            if actual != expected_obj:
                violations.append({"rule": "T6_derived_drift", "detail": f"{label} drifted from catalog.py; run --sync"})

    # 3. 4th-party black-box check: OmpMcpServer.list_tools() === expected-tools.json
    srv_tools = OmpMcpServer().list_tools()
    srv_pairs = [(t["name"], t["annotations"]) for t in srv_tools]
    exp_pairs = [(t["name"], t["annotations"]) for t in expected_tools["tools"]]
    if srv_pairs != exp_pairs:
        violations.append({"rule": "T7_blackbox_mismatch", "detail": "OmpMcpServer.list_tools() does not match expected-tools.json"})

    report = {
        "schema_version": 1,
        "tool": "check_tool_surface.py",
        "status": "PASS" if not violations else "FAIL",
        "tool_count": len(TOOL_CATALOG),
        "violation_count": len(violations),
        "violations": violations,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not violations else 1


if __name__ == "__main__":
    raise SystemExit(main())

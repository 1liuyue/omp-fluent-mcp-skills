"""Single-source-of-truth tool surface sync & 4-way consistency checker (--sync | --check)."""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from omp_platform.security import atomic_write_json

ROOT = Path(__file__).resolve().parents[1]
EXPECTED_TOOLS_PATH = ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "expected-tools.json"
DEP_GRAPH_PATH = ROOT / "docs" / "architecture" / "tool-dependency-graph.json"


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


def _same(left, right):
    # Python's dict equality conflates False with 0 and True with 1.
    return json.dumps(left, sort_keys=True, allow_nan=False) == json.dumps(right, sort_keys=True, allow_nan=False)


def isolated_stdio(root: Path):
    from mcp import StdioServerParameters
    if __package__:
        from .check_all import offline_env
    else:
        from check_all import offline_env

    return StdioServerParameters(
        command=sys.executable, args=['-B', '-m', 'pyfluent_mcp_compat.server'], cwd=root,
        env=offline_env({'PYTHONPATH': str(ROOT / 'src'), 'PYTHONUTF8': '1', 'OMP_FLUENT_BACKEND': 'fake',
                         'OMP_FLUENT_ALLOWED_ROOTS': str(root), 'OMP_FLUENT_WORKDIR': str(root),
                         'OMP_FLUENT_CONFIG': str(root / 'config.toml'),
                         'TEMP': str(root), 'TMP': str(root), 'TMPDIR': str(root)}, root))


async def _wire_violations(expected):
    import anyio
    from mcp.client import Client

    violations = []
    with tempfile.TemporaryDirectory() as temp, anyio.fail_after(60):
        async with Client(isolated_stdio(Path(temp))) as client:
            listed = await client.list_tools()
            tools = {item.name: item for item in listed.tools}
            if listed.next_cursor or len(listed.tools) != len(expected) or tools.keys() != expected.keys():
                violations.append({'rule': 'T7_wire_names', 'detail': 'Unexpected tools/list names or pagination'})
            for name in tools.keys() & expected.keys():
                tool = tools[name]
                actual = {'name': name, 'description': tool.description, 'inputSchema': tool.input_schema,
                          'annotations': tool.annotations.model_dump(by_alias=True, exclude_none=True) if tool.annotations else {}}
                for key, value in expected[name].items():
                    if not _same(value, actual.get(key)):
                        violations.append({'rule': 'T7_wire_mismatch', 'detail': f'{name}.{key}'})
            for arguments, reject in (({'values': [1, 2], 'sample_limit': 1}, False),
                                      ({'values': '[1,2]'}, True), ({'values': [1], 'cores': 1}, True)):
                result = await client.call_tool('field_extract', arguments)
                payload = result.structured_content
                if (not isinstance(payload, dict) or result.is_error != reject
                        or not result.content or result.content[0].type != 'text'
                        or not _same(json.loads(result.content[0].text), payload)
                        or (reject and payload.get('error_code') != 'invalid_arguments')
                        or (not reject and payload.get('sample', {}).get('sample') != [1])):
                    violations.append({'rule': 'T8_wire_call', 'detail': f'field_extract reject={reject}'})
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync or check the 28-tool MCP surface contract.")
    parser.add_argument("--sync", action="store_true", help="Regenerate expected-tools.json and tool-dependency-graph.json.")
    args = parser.parse_args(argv)

    from pyfluent_mcp_compat.catalog import TOOL_CATALOG
    from pyfluent_mcp_compat.server import OmpMcpServer

    expected_tools, dep_graph = build_derived_artifacts()
    if args.sync:
        atomic_write_json(EXPECTED_TOOLS_PATH, expected_tools)
        atomic_write_json(DEP_GRAPH_PATH, dep_graph)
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

    # 1. Exactly 28 flat, 100% annotation-pure tools
    if len(TOOL_CATALOG) != 28:
        violations.append({"rule": "T1_tool_count", "detail": f"Expected 28 tools, got {len(TOOL_CATALOG)}"})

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
        if spec.parameters.get('additionalProperties') is not False or 'kwargs' in spec.parameters['properties']:
            violations.append({'rule': 'T4_flat_schema', 'detail': f'{spec.name}: expected a closed flat object'})
        if spec.variants:
            props = spec.parameters['properties']
            selector = 'action' if 'action' in props else 'mode'
            if (set(spec.variants) != set(props[selector]['enum'])
                    or set(props) - {selector} != {key for pair in spec.variants.values() for fields in pair for key in fields}):
                violations.append({'rule': 'T4_variants', 'detail': spec.name})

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
            if not _same(actual, expected_obj):
                violations.append({"rule": "T6_derived_drift", "detail": f"{label} drifted from catalog.py; run --sync"})

    # Neither the in-process dispatcher nor --sync can attest to SDK registration.
    import anyio
    expected = {
        s.name: dict(name=s.name, inputSchema=s.parameters, annotations=s.to_expected_entry()['annotations'],
                     description=f'[{s.layer}/{s.access}] {s.description}') for s in TOOL_CATALOG
    }
    if not _same({tool['name']: tool for tool in OmpMcpServer.list_tools()}, expected):
        violations.append({'rule': 'T7_dispatch_mismatch', 'detail': 'Dispatcher disagrees with catalog'})
    violations.extend(anyio.run(_wire_violations, expected))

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

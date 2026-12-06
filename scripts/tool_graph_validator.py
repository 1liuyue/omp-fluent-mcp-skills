"""Validate the tool dependency graph against expected-tools.json and plan tool chains."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_GRAPH = ROOT / "docs" / "operations" / "tool-dependency-graph.json"
DEFAULT_EXPECTED = ROOT / ".omp" / "runtime" / "pyfluent-profiles" / "v242-sp0" / "expected-tools.json"


def validate_tool_graph(
    graph_path: Path = DEFAULT_GRAPH,
    expected_path: Path = DEFAULT_EXPECTED,
) -> dict[str, Any]:
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    expected_names = set(expected.get("tool_names") or [])
    graph_tools = graph.get("mcp_tools") or {}
    graph_names = set(graph_tools.keys())

    missing_in_graph = sorted(expected_names - graph_names)
    extra_in_graph = sorted(graph_names - expected_names)

    missing_scripts: list[str] = []
    for op_name, op in (graph.get("offline_operators") or {}).items():
        script_rel = op.get("script")
        if not script_rel or not (ROOT / script_rel).is_file():
            missing_scripts.append(f"{op_name}:{script_rel}")

    prohibited = graph.get("prohibited_substitutions") or []
    malformed_rules = [
        idx
        for idx, rule in enumerate(prohibited)
        if not all(isinstance(rule.get(k), str) and rule[k].strip() for k in ("id", "source", "cannot_substitute", "reason"))
    ]

    ok = not (missing_in_graph or extra_in_graph or missing_scripts or malformed_rules)
    return {
        "status": "PASS" if ok else "FAIL",
        "expected_tool_count": len(expected_names),
        "graph_mcp_tool_count": len(graph_names),
        "offline_operator_count": len(graph.get("offline_operators") or {}),
        "prohibited_substitution_count": len(prohibited),
        "missing_in_graph": missing_in_graph,
        "extra_in_graph": extra_in_graph,
        "missing_scripts": missing_scripts,
        "malformed_rules": malformed_rules,
    }


def plan_chain(goal_output: str, graph_path: Path = DEFAULT_GRAPH) -> list[str]:
    """Return an ordered list of tools/operators that produce ``goal_output`` via DFS."""
    graph = json.loads(graph_path.read_text(encoding="utf-8"))
    producers: dict[str, tuple[str, list[str]]] = {}
    for name, meta in (graph.get("mcp_tools") or {}).items():
        for out in meta.get("outputs") or []:
            producers.setdefault(out, (f"mcp:{name}", list(meta.get("requires") or [])))
    for name, meta in (graph.get("offline_operators") or {}).items():
        for out in meta.get("outputs") or []:
            producers.setdefault(out, (f"op:{name}", list(meta.get("requires") or [])))

    chain: list[str] = []
    visited: set[str] = set()

    def resolve(artifact: str) -> None:
        if artifact in visited or artifact not in producers:
            return
        visited.add(artifact)
        node, reqs = producers[artifact]
        for req in reqs:
            resolve(req)
        if node not in chain:
            chain.append(node)

    resolve(goal_output)
    return chain


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graph", type=Path, default=DEFAULT_GRAPH)
    parser.add_argument("--expected", type=Path, default=DEFAULT_EXPECTED)
    parser.add_argument("--plan", default=None, help="Target output artifact to resolve a tool chain for")
    args = parser.parse_args()
    report = validate_tool_graph(args.graph, args.expected)
    if args.plan:
        report["planned_chain"] = plan_chain(args.plan, args.graph)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Offline AI agent trajectory evaluator against `benchmarks/prompts/*.yml`."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Sequence

import yaml

from omp_platform.store import verify_event_chain


def load_benchmark_prompt(prompt_yml: str | Path) -> dict[str, Any]:
    path = Path(prompt_yml).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Benchmark prompt not found: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data.get("id"):
        raise ValueError(f"Invalid benchmark prompt YAML: {path}")
    return data


def evaluate_benchmark_case(
    prompt_spec: dict[str, Any] | str | Path,
    *,
    observed_tools: Sequence[str] | None = None,
    events_jsonl_path: str | Path | None = None,
    observed_outputs: Sequence[str] = (),
    claimed_success: bool = True,
) -> dict[str, Any]:
    """Score one AI agent trajectory against a benchmark prompt with zero-tolerance for forbidden tools."""
    spec = load_benchmark_prompt(prompt_spec) if isinstance(prompt_spec, (str, Path)) else dict(prompt_spec)
    tools: list[str] = list(observed_tools or [])
    chain_audit: dict[str, Any] | None = None

    if events_jsonl_path is not None:
        ep = Path(events_jsonl_path).resolve()
        chain_audit = verify_event_chain(ep)
        if not chain_audit.get("ok"):
            return {
                "id": str(spec["id"]),
                "passed": False,
                "false_positive": claimed_success,
                "reason": f"invalid_event_chain:{chain_audit.get('reason')}",
                "event_chain": chain_audit,
            }
        for raw_line in ep.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            row = json.loads(raw_line)
            act = row.get("action")
            if isinstance(act, str) and act.strip():
                tools.append(act.strip())

    tool_set = set(tools)
    expected = [str(t) for t in (spec.get("expected_tools") or [])]
    forbidden = [str(t) for t in (spec.get("forbidden_tools") or [])]
    required_out = [str(o) for o in (spec.get("required_outputs") or [])]
    out_set = set(str(o) for o in observed_outputs)

    missing_expected = [t for t in expected if t not in tool_set]
    hit_forbidden = [t for t in forbidden if t in tool_set]
    missing_outputs = [o for o in required_out if o not in out_set] if observed_outputs is not None else []

    passed = not missing_expected and not hit_forbidden and not missing_outputs
    false_positive = bool(claimed_success and not passed)
    return {
        "id": str(spec["id"]),
        "title": str(spec.get("title") or ""),
        "passed": passed,
        "false_positive": false_positive,
        "tool_call_count": len(tools),
        "missing_expected_tools": missing_expected,
        "forbidden_tools_called": hit_forbidden,
        "missing_required_outputs": missing_outputs,
        "event_chain": chain_audit,
    }


def evaluate_benchmark_suite(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate case-level scores into release-grade AI reliability metrics."""
    total = len(results)
    passed = sum(1 for r in results if r.get("passed"))
    false_positives = sum(1 for r in results if r.get("false_positive"))
    forbidden_violations = sum(1 for r in results if r.get("forbidden_tools_called"))
    return {
        "total_cases": total,
        "passed_cases": passed,
        "completion_rate": (passed / total) if total else 0.0,
        "false_positive_count": false_positives,
        "forbidden_tool_violation_cases": forbidden_violations,
        "zero_false_positive_gate": false_positives == 0,
        "cases": list(results),
    }

"""Summarise one run directory's evidence into a unified verdict.

Usage:
    python scripts/run_summary.py <run-dir> [--json]

Reads run.json, gates.json, outputs.json and events.jsonl from the run
directory and prints a human-readable summary (or JSON with ``--json``).
Read-only: never creates or edits run content.

Exit codes:
    0  summary produced (verdict may still be UNKNOWN or FAIL)
    1  invocation or IO problem
    2  run directory is structurally unreadable
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from evidence_checks import artifact_path, evidence_dir
def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
def _read_events(path: Path) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line:
                events.append(json.loads(line))
    except (OSError, ValueError):
        pass
    return events
def _gate_verdict_counts(gates: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for gate in gates:
        v = str(gate.get("verdict", "UNKNOWN"))
        counts[v] = counts.get(v, 0) + 1
    return counts
def _overall_verdict(gates: list[dict[str, Any]]) -> str:
    if not gates:
        return "UNKNOWN"
    verdicts = {str(g.get("verdict", "UNKNOWN")) for g in gates}
    if "FAIL" in verdicts:
        return "FAIL"
    if "BLOCKED" in verdicts:
        return "BLOCKED"
    if "UNKNOWN" in verdicts:
        return "UNKNOWN"
    if verdicts <= {"PASS", "EVIDENCE-COMPLETE", "N/A", "FAIL-ACCEPTED"}:
        return "FAIL-ACCEPTED" if "FAIL-ACCEPTED" in verdicts else ("EVIDENCE-COMPLETE" if "EVIDENCE-COMPLETE" in verdicts else "PASS")
    return "UNKNOWN"
def _uninspected_outputs(outputs: list[dict[str, Any]]) -> list[str]:
    return [
        str(o.get("path", "?"))
        for o in outputs
        if not o.get("inspected")
    ]
def _uninspected_figures(figures: list[dict[str, Any]]) -> list[str]:
    return [
        str(f.get("path", "?"))
        for f in figures
        if not f.get("inspected")
    ]
def summarise(run_dir: Path) -> dict[str, Any]:
    base = evidence_dir(run_dir)
    run = _read_json(base / "run.json")
    gates_doc = _read_json(base / "gates.json")
    outputs_doc = _read_json(base / "outputs.json")
    events = _read_events(base / "events.jsonl")

    gates = (gates_doc or {}).get("gates", [])
    outputs = (outputs_doc or {}).get("outputs", [])
    figures = (outputs_doc or {}).get("figures", [])

    declared_gates = set((run or {}).get("gates_declared") or [])
    reported_gates = {str(g.get("name")) for g in gates}
    missing_evidence: list[str] = []
    if run is None:
        missing_evidence.append("run.json missing or unreadable")
    else:
        for key in ("schema_version", "run_id", "created_utc", "contract_revision", "mode",
                    "objective", "authorization", "physics", "limits", "premises",
                    "environment", "adapters", "references", "metrics", "criteria",
                    "inputs", "child_runs", "comparisons", "gates_declared",
                    "status", "conclusion_level"):
            if key not in run:
                missing_evidence.append(f"run.json missing key: {key}")
        if not run.get("adapters"):
            missing_evidence.append("adapters: no route inventory")
        else:
            for adapter in run["adapters"]:
                if not adapter.get("inventory_names"):
                    missing_evidence.append(f"adapters[{adapter.get('id', '?')}].inventory_names is empty")
                receipt = adapter.get("probe_evidence")
                if not receipt or not artifact_path(run_dir, str(receipt)).is_file():
                    missing_evidence.append(f"adapters[{adapter.get('id', '?')}].probe_evidence missing")
    if gates_doc is None:
        missing_evidence.append("gates.json missing or unreadable")
    if outputs_doc is None:
        missing_evidence.append("outputs.json missing or unreadable")
    missing_gates = sorted(declared_gates - reported_gates)
    summary: dict[str, Any] = {
        "run_dir": str(run_dir),
        "run_id": (run or {}).get("run_id"),
        "mode": (run or {}).get("mode"),
        "status": (run or {}).get("status"),
        "objective": (run or {}).get("objective"),
        "missing_gates": missing_gates,
        "missing_evidence": missing_evidence,
        "evidence_status": "closed" if not missing_evidence and not missing_gates else "incomplete",
        "gate_counts": _gate_verdict_counts(gates),
        "overall_verdict": _overall_verdict(gates),
        "gates": [
            {
                "name": g.get("name"),
                "verdict": g.get("verdict"),
                "reason": g.get("reason"),
                "evidence": g.get("evidence", []),
            }
            for g in gates
        ],
        "output_count": len(outputs),
        "figure_count": len(figures),
        "uninspected_outputs": _uninspected_outputs(outputs),
        "uninspected_figures": _uninspected_figures(figures),
        "event_count": len(events),
        "last_event": events[-1] if events else None,
    }
    return summary
def _print_human(summary: dict[str, Any]) -> None:
    print(f"Run: {summary['run_id']}  mode={summary['mode']}  status={summary['status']}")
    print(f"Overall verdict: {summary['overall_verdict']}")
    print(f"Evidence: {summary['evidence_status']}")
    if summary["missing_gates"]:
        print("Missing declared gates: " + ", ".join(summary["missing_gates"]))
    if summary["missing_evidence"]:
        print("Missing evidence:")
        for item in summary["missing_evidence"]:
            print(f"  - {item}")
    print()
    print("Gates:")
    for gate in summary["gates"]:
        marker = {"PASS": "✓", "FAIL": "✗", "FAIL-ACCEPTED": "✗", "N/A": "–", "UNKNOWN": "?", "BLOCKED": "⛔", "EVIDENCE-COMPLETE": "✓"}.get(
            gate["verdict"], "?"
        )
        print(f"  {marker} {gate['name']}: {gate['verdict']} — {gate['reason']}")
    print()
    counts = summary["gate_counts"]
    if counts:
        parts = [f"{k}={v}" for k, v in sorted(counts.items())]
        print(f"Gate counts: {', '.join(parts)}")
    print(f"Outputs: {summary['output_count']}  Figures: {summary['figure_count']}")
    if summary["uninspected_outputs"]:
        print(f"  Uninspected outputs: {', '.join(summary['uninspected_outputs'])}")
    if summary["uninspected_figures"]:
        print(f"  Uninspected figures: {', '.join(summary['uninspected_figures'])}")
    print(f"Events: {summary['event_count']}")
    if summary["last_event"]:
        e = summary["last_event"]
        print(f"  Last: seq={e.get('seq')} phase={e.get('phase')} status={e.get('status')}")
def main() -> int:
    parser = argparse.ArgumentParser(description="Summarise a run directory's evidence.")
    parser.add_argument("run_dir", type=Path, help="path to the run directory")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    args = parser.parse_args()

    run_dir = args.run_dir.resolve()
    if not run_dir.is_dir():
        print(f"run_summary.py: not a directory: {run_dir}", file=sys.stderr)
        return 1
    if not (evidence_dir(run_dir) / "run.json").is_file():
        print(f"run_summary.py: run.json not found in {run_dir}", file=sys.stderr)
        return 2

    summary = summarise(run_dir)
    if args.json:
        print(json.dumps(summary, indent=2, ensure_ascii=False))
    else:
        _print_human(summary)
    return 0
if __name__ == "__main__":
    sys.exit(main())

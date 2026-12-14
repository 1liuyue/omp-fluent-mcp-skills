"""Summarise one run directory through the shared Human Summary projection; read-only."""
from __future__ import annotations
import argparse
import json
import sys
from pathlib import Path
from typing import Any
from evidence_checks import artifact_path, current_version, evidence_dir
import summary_projection


def _read_text(path: Path) -> tuple[dict[str, Any], str | None]:
    try: raw = path.read_bytes()
    except FileNotFoundError: return {"status": "missing", "error": "artifact file does not exist"}, None
    except OSError as exc: return {"status": "missing", "error": str(exc)}, None
    if not raw: return {"status": "empty", "error": "artifact file is empty"}, None
    try: return {"status": "ok", "error": None}, raw.decode("utf-8")
    except UnicodeDecodeError as exc: return {"status": "invalid_encoding", "error": str(exc)}, None
def _read_json(path: Path) -> tuple[dict[str, Any], Any]:
    fact, text = _read_text(path)
    if text is None: return fact, None
    parsed = summary_projection.parse_json(text)
    return {"status": parsed["status"], "error": parsed["error"]}, parsed["data"]

def _facts(run_dir: Path) -> dict[str, Any]:
    base, artifacts, docs, events_text = evidence_dir(run_dir), {}, {}, None
    for name in summary_projection.CONTROL_ARTIFACTS:
        if name.endswith(".jsonl"): artifacts[name], events_text = _read_text(base / name)
        else:
            artifacts[name], data = _read_json(base / name)
            if artifacts[name]["status"] == "ok": docs[name[:-5]] = data
    run = docs.get("run") if isinstance(docs.get("run"), dict) else {}
    adapters = [{"id": adapter.get("id", "?"), "inventory_names": adapter.get("inventory_names"), "probe_present": bool(adapter.get("probe_evidence")) and artifact_path(run_dir, str(adapter.get("probe_evidence"))).is_file()} for adapter in (run.get("adapters") if isinstance(run.get("adapters"), list) else []) if isinstance(adapter, dict)]
    _, review = _read_json(artifact_path(run_dir, "reviews/review_summary.json"))
    l4a = {filename: payload for filename in summary_projection.L4A_ARTIFACTS for fact, payload in [_read_json(artifact_path(run_dir, f"derived/{filename}"))] if fact["status"] == "ok" and isinstance(payload, dict)}
    manifest = docs.get("manifest") if isinstance(docs.get("manifest"), dict) else {}
    entries = [entry for entry in (manifest.get("artifacts") or {}).values() if isinstance(entry, dict) and entry.get("kind") == "receipt"] if isinstance(manifest.get("artifacts"), dict) else []
    latest = summary_projection.latest_error_receipt(entries)
    body = _read_json(artifact_path(run_dir, str(latest.get("path") or "")))[1] if latest is not None else None
    return {"run_dir": str(run_dir), "layout": "legacy" if base == run_dir else "evidence", "default_version": current_version(run_dir), "structural": not isinstance(docs.get("run"), dict), "artifacts": artifacts, "run": docs.get("run"), "gates": docs.get("gates"), "outputs": docs.get("outputs"), "current": docs.get("current"), "manifest": docs.get("manifest"), "events_text": events_text, "adapter_evidence": adapters, "review": review if isinstance(review, dict) else None, "review_audit_trail": artifact_path(run_dir, "reviews/decision_audit_trail.md").is_file(), "l4a_receipts": l4a, "error_receipts": entries, "latest_error_receipt": body}


def _print_human(summary: dict[str, Any]) -> None:
    print(f"Run: {summary['run_id']}  mode={summary['mode']}  status={summary['status']}")
    print(f"Overall verdict: {summary['overall_verdict']}")
    print(f"Evidence: {summary['evidence_status']}")
    if summary["missing_gates"]: print("Missing declared gates: " + ", ".join(summary["missing_gates"]))
    for item in summary["missing_evidence"]: print(f"  - {item}")
    print(f"Closure: closed={summary['closure']['closed']}  delivery={summary['closure']['delivery']}  open={summary['closure']['open_gates']}")
    print(f"Current: result={summary['current']['result_version']}  status={summary['current']['status']}")
    for gate in summary["gates"]: print(f"  {gate['verdict']:>16} {gate['name']}: {gate['reason']}")
    print(f"Outputs: {summary['output_count']}  Figures: {summary['figure_count']}  Events: {summary['event_count']}  Parse errors: {len(summary['event_parse_errors'])}")
    if summary["review"]["status"] != "missing": print(f"Review: {summary['review']['status']}  packets={summary['review']['packet_count']}  dissent={summary['review']['dissent_count']}")
    if summary["l4a"]: print("L4a: " + ", ".join(f"{item['locator']}={item['status']}" for item in summary["l4a"]))
    print(f"Error receipts: {summary['error_receipts']['count']}")

def main() -> int:
    parser = argparse.ArgumentParser(description="Summarise a run directory's evidence.")
    parser.add_argument("run_dir", type=Path, help="path to the run directory")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text")
    args = parser.parse_args()
    run_dir = args.run_dir.resolve()
    if not run_dir.is_dir():
        print(f"run_summary.py: not a directory: {run_dir}", file=sys.stderr); return 1
    if not (evidence_dir(run_dir) / "run.json").is_file():
        print(f"run_summary.py: run.json not found in {run_dir}", file=sys.stderr); return 2
    summary = summary_projection.project(_facts(run_dir))
    if args.json: print(json.dumps(summary, indent=2, ensure_ascii=False))
    else: _print_human(summary)
    return 0

if __name__ == "__main__":
    sys.exit(main())

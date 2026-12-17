"""Pure stdlib-only Human Summary projection shared by every human view.
Adapters own IO and hand preloaded facts to :func:`project`; this module owns
declared-gate completeness, evidence health, event parsing, current facts,
canonical closure and receipt display. Gate policy stays in ``gate_projection``.
"""
from __future__ import annotations
from collections import Counter
import json
import math
from typing import Any, Mapping, Sequence
import gate_projection
from gate_table import RUN_KEYS
SCHEMA = "human-summary/1"
CONTROL_ARTIFACTS = ("run.json", "gates.json", "outputs.json", "events.jsonl", "current.json", "manifest.json")
L4A_ARTIFACTS = tuple(sorted(name for name, spec in gate_projection.L4A_GATE_TABLE.items() if not spec.get("reserved")))
_REQUIRED = frozenset({"run.json", "gates.json", "outputs.json", "events.jsonl"})
VERDICTS = frozenset({gate_projection.PASS, gate_projection.EVIDENCE_COMPLETE, gate_projection.FAIL, gate_projection.FAIL_ACCEPTED, gate_projection.UNKNOWN, gate_projection.NOT_APPLICABLE, gate_projection.BLOCKED})
def _reject_constant(value: str) -> Any: raise ValueError(f"non-finite JSON constant: {value}")
def _non_finite(value: Any) -> bool: return (isinstance(value, float) and not math.isfinite(value)) or (isinstance(value, dict) and any(_non_finite(item) for item in value.values())) or (isinstance(value, (list, tuple)) and any(_non_finite(item) for item in value))
def _doc(value: Any) -> dict[str, Any]: return value if isinstance(value, dict) else {}
def _entries(value: Any) -> list[dict[str, Any]]: return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []
def _text(value: Any) -> str: return "" if value is None else str(value)
def _first(*values: Any) -> Any: return next((value for value in values if value is not None and not isinstance(value, (dict, list)) and str(value).strip()), None)
def _int(value: Any) -> int: return value if isinstance(value, int) and not isinstance(value, bool) else int(value) if isinstance(value, str) and value.strip().lstrip("-").isdigit() else 0
def normalize_verdict(value: Any) -> str: text = value.strip() if isinstance(value, str) else ""; return text if text in VERDICTS else gate_projection.UNKNOWN
def _version_number(value: Any) -> int: return int(_text(value)[1:]) if _text(value).startswith("v") and _text(value)[1:].isdigit() else 0
def parse_json(text: str) -> dict[str, Any]:
    try: data = json.loads(text, parse_constant=_reject_constant)
    except ValueError as exc: return {"status": "invalid_json", "data": None, "error": str(exc)}
    return {"status": "non_finite", "data": None, "error": "non-finite float in JSON"} if _non_finite(data) else {"status": "ok", "data": data, "error": None}
def latest_error_receipt(entries: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    items = [item for item in entries if isinstance(item, Mapping)]
    return max(items, key=lambda item: (_version_number(item.get("result_version")), _text(item.get("path")))) if items else None
def _events(text: Any) -> tuple[int, dict[str, Any] | None, list[dict[str, Any]]]:
    count, last, errors = 0, None, []
    for number, line in enumerate(_text(text).splitlines(), start=1):
        if not line.strip(): continue
        parsed = parse_json(line)
        if parsed["status"] != "ok": errors.append({"line": number, "error": parsed["error"]})
        elif not isinstance(parsed["data"], dict): errors.append({"line": number, "error": "event line is not a JSON object"})
        else: count, last = count + 1, parsed["data"]
    return count, last, errors
def _gates(run: Mapping[str, Any], gates_doc: Mapping[str, Any]) -> tuple[list[str], list[str], list[str], list[str], list[str], str, dict[str, dict[str, Any]]]:
    entries = _entries(gates_doc.get("gates"))
    occurrences = Counter(_text(entry.get("name")) for entry in entries if entry.get("name"))
    reported, duplicates = sorted(occurrences), sorted(name for name, count in occurrences.items() if count > 1)
    value = run.get("gates_declared")
    declared, declaration = ([str(name) for name in value if str(name).strip()], "declared") if isinstance(value, list) else (reported, "legacy")
    by_name = {_text(entry.get("name")): {"name": _text(entry.get("name")), "verdict": normalize_verdict(entry.get("verdict")), "reason": _text(entry.get("reason")), "evidence": entry.get("evidence") if isinstance(entry.get("evidence"), list) else []} for entry in entries if entry.get("name")}
    return declared, reported, sorted(set(declared) - set(reported)), duplicates, sorted(set(reported) - set(declared)) if declaration == "declared" else [], declaration, by_name
def _evidence(facts: Mapping[str, Any], run: Mapping[str, Any], parse_errors: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    artifacts = facts.get("artifacts") if isinstance(facts.get("artifacts"), dict) else {}
    run_ok = (artifacts.get("run.json") or {}).get("status") == "ok" if isinstance(artifacts.get("run.json"), dict) else False
    health = [{**row, "ok": row["status"] == "ok"} for row in ({"name": name, "status": _text((artifacts.get(name) or {}).get("status") or "missing") if isinstance(artifacts.get(name), dict) else "missing", "error": (artifacts.get(name) or {}).get("error") if isinstance(artifacts.get(name), dict) else None} for name in CONTROL_ARTIFACTS)]
    missing = [f"{row['name']} missing or unreadable" for row in health if row["name"] in _REQUIRED and not row["ok"]]
    if run_ok:
        missing.extend(f"run.json missing key: {key}" for key in RUN_KEYS if key not in run)
        adapters = _entries(run.get("adapters"))
        if not adapters: missing.append("adapters: no route inventory")
        else:
            supplied = facts.get("adapter_evidence")
            rows = _entries(supplied) if isinstance(supplied, list) else [{"id": adapter.get("id", "?"), "inventory_names": adapter.get("inventory_names"), "probe_present": bool(adapter.get("probe_evidence"))} for adapter in adapters]
            for row in rows:
                if not row.get("inventory_names"): missing.append(f"adapters[{row.get('id', '?')}].inventory_names is empty")
                if row.get("probe_present") is not True: missing.append(f"adapters[{row.get('id', '?')}].probe_evidence missing")
    missing.extend(f"events.jsonl line {error['line']} unreadable: {error['error']}" for error in parse_errors)
    return health, list(dict.fromkeys(missing))
def _current(facts: Mapping[str, Any], current: Mapping[str, Any], manifest: Mapping[str, Any], run: Mapping[str, Any]) -> tuple[Any, Any, Any, Any]:
    mc, artifacts = _doc(manifest.get("current")), _doc(manifest.get("artifacts"))
    artifact_path = lambda cid: (artifacts.get(cid) or {}).get("path") if isinstance(artifacts.get(cid), dict) else None
    input_path = lambda role: next((entry.get("path") for entry in _entries(run.get("inputs")) if _text(entry.get("role")) == role), None)
    return (_first(current.get("result_version"), mc.get("result_version"), facts.get("default_version"), "v1"), _first(current.get("case_path"), current.get("case"), mc.get("case_path"), mc.get("case"), artifact_path("case"), input_path("case")), _first(current.get("dat_path"), current.get("dat"), mc.get("dat_path"), mc.get("dat"), artifact_path("data"), input_path("data")), _first(current.get("status"), mc.get("status"), run.get("status")))
def _review(facts: Mapping[str, Any]) -> dict[str, Any]:
    doc, audit = facts.get("review"), bool(facts.get("review_audit_trail")); chain = doc.get("chain_intact") if isinstance(doc, dict) else None
    return {"status": "missing", "available": False, "chain_intact": None, "packet_count": 0, "dissent_count": 0, "final_ai_verdict": None, "severity_counts": None, "has_audit_trail": audit} if not isinstance(doc, dict) else {"status": _text(doc.get("status")) or ("broken" if chain is False else ("intact" if chain is True else "unknown")), "available": True, "chain_intact": chain if isinstance(chain, bool) else None, "packet_count": _int(doc.get("packet_count")), "dissent_count": _int(doc.get("dissent_count")), "final_ai_verdict": doc.get("final_ai_verdict"), "severity_counts": doc.get("severity_counts") if isinstance(doc.get("severity_counts"), dict) else None, "has_audit_trail": audit}
def _l4a(facts: Mapping[str, Any]) -> list[dict[str, Any]]:
    receipts, projected = facts.get("l4a_receipts") if isinstance(facts.get("l4a_receipts"), dict) else {}, []
    for filename in L4A_ARTIFACTS:
        payload = receipts.get(filename)
        if not isinstance(payload, dict): continue
        confidence, rollback = _doc(payload.get("confidence")), _doc(payload.get("rollback")); target = _text(rollback.get("target") or payload.get("rollback_target"))
        unverified = list(confidence.get("limitations") or []) if isinstance(confidence.get("limitations"), list) else []; unverified.extend(payload["warnings"] if isinstance(payload.get("warnings"), list) else [])
        projected.append({"locator": _text(payload.get("locator") or f"derived/{filename}"), "status": _text(payload.get("evidence_status") or payload.get("status") or gate_projection.UNKNOWN), "confidence_level": _text(confidence.get("level")) or None, "rollback_required": target == "L0", "rollback_target": target if target == "L0" else "", "rollback_reason": _text(rollback.get("reason")), "unverified": list(dict.fromkeys(str(item) for item in unverified))})
    return projected
def _errors(facts: Mapping[str, Any]) -> dict[str, Any]:
    entries = [entry for entry in _entries(facts.get("error_receipts")) if entry.get("step") == "error"]; latest = latest_error_receipt(entries)
    body = facts.get("latest_error_receipt") if isinstance(facts.get("latest_error_receipt"), dict) else {}
    detail = None if latest is None else {"path": latest.get("path"), "step": latest.get("step"), "producer": latest.get("producer"), "result_version": latest.get("result_version"), "sha256": latest.get("sha256"), "inspected": bool(latest.get("inspected")), "status": body.get("status"), "error_code": body.get("error_code"), "error_class": body.get("error_class"), "tool": body.get("tool"), "route": body.get("route"), "recovery": _doc(body.get("recovery")).get("kind")}
    return {"count": len(entries), "inspected": sum(1 for entry in entries if entry.get("inspected")), "latest": detail}
def project(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Project preloaded run facts into the stable Human Summary shape."""
    facts = facts if isinstance(facts, Mapping) else {}
    run, gates_doc, outputs_doc, current_doc, manifest = (_doc(facts.get(key)) for key in ("run", "gates", "outputs", "current", "manifest"))
    declared, reported, missing, duplicates, undeclared, declaration, by_name = _gates(run, gates_doc)
    event_count, last_event, parse_errors = _events(facts.get("events_text"))
    health, missing_evidence = _evidence(facts, run, parse_errors)
    evidence_status = "closed" if not (missing_evidence or missing or duplicates or undeclared) else "incomplete"
    closure = gate_projection.closure(by_name, declared)
    version, case_path, dat_path, current_status = _current(facts, current_doc, manifest, run)
    outputs, figures = _entries(outputs_doc.get("outputs")), _entries(outputs_doc.get("figures"))
    counts: dict[str, int] = {}
    for entry in by_name.values(): counts[entry["verdict"]] = counts.get(entry["verdict"], 0) + 1
    return {
        "schema": SCHEMA, "run_dir": _text(facts.get("run_dir")), "layout": _text(facts.get("layout") or "legacy"),
        "run_id": run.get("run_id"), "mode": run.get("mode"), "status": run.get("status"), "objective": run.get("objective") if isinstance(run.get("objective"), dict) else None,
        "declaration": declaration, "declared_gates": declared, "reported_gates": reported, "missing_gates": missing, "duplicate_gates": duplicates, "undeclared_gates": undeclared,
        "evidence": {"status": evidence_status, "artifacts": health, "missing": missing_evidence}, "evidence_status": evidence_status, "missing_evidence": missing_evidence,
        "event_count": event_count, "last_event": last_event, "event_parse_errors": parse_errors,
        "current": {"result_version": version, "case_path": case_path, "dat_path": dat_path, "status": current_status},
        "gate_counts": counts, "gates": [by_name[name] for name in sorted(by_name)], "closure": closure,
        "overall_verdict": gate_projection.overall(structural=bool(facts.get("structural")), closed=closure["closed"], inputs_rechecked=bool(facts.get("inputs_rechecked", True))),
        "output_count": len(outputs), "figure_count": len(figures),
        "uninspected_outputs": [_text(entry.get("path") or "?") for entry in outputs if not entry.get("inspected")],
        "uninspected_figures": [_text(entry.get("path") or "?") for entry in figures if not entry.get("inspected")],
        "review": _review(facts), "l4a": _l4a(facts), "error_receipts": _errors(facts),
    }
__all__ = ["CONTROL_ARTIFACTS", "L4A_ARTIFACTS", "SCHEMA", "VERDICTS", "latest_error_receipt", "normalize_verdict", "parse_json", "project"]

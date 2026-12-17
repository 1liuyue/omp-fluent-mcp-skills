"""Pure stdlib-only gate projection kernel shared by runtime and validator.
Adapters own IO, finite JSON, path/hash/time checks and exit codes; this module owns policy.
"""
from __future__ import annotations
from typing import Any, Mapping, Sequence
from gate_table import default_contract

PASS, EVIDENCE_COMPLETE, FAIL = "PASS", "EVIDENCE-COMPLETE", "FAIL"
FAIL_ACCEPTED, UNKNOWN, NOT_APPLICABLE, BLOCKED = "FAIL-ACCEPTED", "UNKNOWN", "N/A", "BLOCKED"
if frozenset({PASS, EVIDENCE_COMPLETE, FAIL, FAIL_ACCEPTED, UNKNOWN, NOT_APPLICABLE, BLOCKED}) != frozenset(default_contract().verdicts): raise RuntimeError("gate_projection vocabulary is out of sync with gate_table")
POSITIVE_VERDICTS, BLOCKING_VERDICTS = frozenset({PASS, EVIDENCE_COMPLETE}), frozenset({FAIL, UNKNOWN, BLOCKED})
CITED_VERDICTS, CLOSED_VERDICTS = frozenset({PASS, EVIDENCE_COMPLETE, FAIL, FAIL_ACCEPTED}), frozenset({PASS, NOT_APPLICABLE})
BLOCKER_CODE, DEPENDENCY_CODE, PREMISE_CODE, EVIDENCE_CODE = "preflight.blocker-unresolved", "gate.dependency", "premise.verdict", "gate.evidence-absent"
_SIGNOFF_FIELDS = ("accepted_by", "consequence", "approver", "approval_method", "signoff")
_EMPTY: dict[str, Any] = {"verdict": UNKNOWN, "reason": "", "evidence": (), "evidence_ok": False, "signed": None}
L4A_GATE_TABLE = {name: {"gate": gate, "evidence": "derived/wall_resolution.json" if name == "l4a_yplus_audit.json" else "derived/" + name, "rollback_delivery": name in {"l4a_field_validation.json", "l4a_sensitivity.json"}, "reserved": name in {"l4a_time_step.json", "l4a_stationarity.json", "l4a_cross_run.json"}} for name, gate in (("l4a_field_validation.json", "reference_consistency"), ("l4a_yplus_audit.json", "wall_resolution"), ("l4a_gci.json", "grid_independence"), ("l4a_time_step.json", "time_step_independence"), ("l4a_stationarity.json", "statistical_stationarity"), ("l4a_cross_run.json", "cross_run_comparability"), ("l4a_sensitivity.json", "grid_independence"))}
DELIVERY_EVIDENCE = ("run.json", "events.jsonl", "gates.json", "outputs.json")
def weaken_verdict(verdict: str, envelope: Mapping[str, Any]) -> str:
    return UNKNOWN if verdict in POSITIVE_VERDICTS and (envelope.get("sensitivity_only") is True or (envelope.get("status") == "WARN" and envelope.get("confidence_level") in {"LOW", "INSUFFICIENT"})) else verdict
def premise_outcome(premise: str, verdict: str, premises: Mapping[str, Any]) -> tuple[str, str]:
    """False premise -> N/A; always/true premise + N/A invalid; null premise caps positives."""
    if premise == "always": return (UNKNOWN, "a core gate is always applicable and cannot be N/A") if verdict == NOT_APPLICABLE else (verdict, "")
    value = premises.get(premise)
    if value is False: return (verdict, "") if verdict == NOT_APPLICABLE else (NOT_APPLICABLE, f"premise {premise!r} is false, so the verdict must be N/A")
    if value is True and verdict == NOT_APPLICABLE: return UNKNOWN, f"premise {premise!r} is true, so N/A contradicts run.json"
    if value is None and verdict in POSITIVE_VERDICTS: return UNKNOWN, f"an undetermined premise cannot support {verdict}"
    return verdict, ""
def attribute_blockers(name: str, blockers: Sequence[Mapping[str, Any]]) -> list[Mapping[str, Any]]: return [b for b in blockers if name == "delivery" or b.get("gate") == name]
def accepted_failure(entry: Any) -> bool:
    return isinstance(entry, dict) and entry.get("verdict") == FAIL_ACCEPTED and bool(entry.get("accepted_by")) and bool(entry.get("consequence")) and isinstance(entry.get("signoff"), dict) and bool(entry.get("signoff"))
def _same_subject(candidate: Mapping[str, Any], previous: Mapping[str, Any]) -> bool:
    return (sorted(map(str, previous.get("criterion_ids") or [])) == sorted(map(str, candidate.get("criteria") or [])) and (previous.get("observed") or {}) == (candidate.get("observed") or {}) and sorted(map(str, previous.get("evidence") or [])) == sorted(map(str, candidate.get("evidence") or [])))
def policy_findings(gates, premises, premise_of, declared, upstream, blockers):
    """Yield (name, reason_code, message) for premise/blocker/dependency violations."""
    for name, entry in gates.items():
        verdict = entry.get("verdict")
        _, message = premise_outcome(premise_of.get(name, "always"), verdict, premises)
        if message: yield name, PREMISE_CODE, message
        blocked = attribute_blockers(name, blockers)
        if blocked and verdict in POSITIVE_VERDICTS | {FAIL_ACCEPTED} and not accepted_failure(entry):
            codes = ", ".join(str(b.get("code") or b.get("check") or "preflight-blocker") for b in blocked)
            yield name, BLOCKER_CODE, f"Preflight blockers unresolved for {name}: {codes}"
        if verdict not in POSITIVE_VERDICTS: continue
        for parent in sorted(upstream(name)):
            if parent not in declared: continue
            parent_entry = gates.get(parent)
            state = str(parent_entry.get("verdict")) if isinstance(parent_entry, dict) else "MISSING"
            if parent_entry is None or state in BLOCKING_VERDICTS:
                yield name, DEPENDENCY_CODE, f"{name} is {verdict} while upstream {parent} is {state}; upstream failure blocks dependent claims, and peers never carry each other"
def closure(gates: Mapping[str, Mapping[str, Any]], declared: Sequence[str]) -> dict[str, Any]:
    """Closed iff every declared gate is PASS/N/A and delivery is PASS; FAIL-ACCEPTED stays open."""
    open_gates = []
    for name in sorted(declared):
        verdict = "MISSING" if (entry := gates.get(name)) is None else str(entry.get("verdict"))
        if verdict not in CLOSED_VERDICTS: open_gates.append({"name": name, "verdict": verdict})
    delivery = (gates.get("delivery") or {}).get("verdict")
    return {"closed": not open_gates and delivery == PASS, "delivery": delivery, "open_gates": open_gates,
            "gates": [{"name": n, "verdict": (gates.get(n) or {}).get("verdict")} for n in sorted(declared)]}
def overall(*, structural: bool, closed: bool, inputs_rechecked: bool) -> str:
    return FAIL if structural else ("UNCLOSED" if not closed or not inputs_rechecked else PASS)
def project(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Project normalized facts into verdicts, reasons, closure and overall status."""
    declared = list(facts.get("declared") or ()); order = list(facts.get("order") or declared)
    upstream, blockers = facts.get("upstream") or {}, facts.get("blockers") or []
    premises, premise_of = facts.get("premises") or {}, facts.get("premise_of") or {}
    candidates, verdicts, entries = facts.get("candidates") or {}, {}, {}
    for name in order:
        candidate = candidates.get(name) or _EMPTY
        verdict = str(candidate.get("verdict") or UNKNOWN); reason, code = str(candidate.get("reason") or ""), "gate.measured"
        fields = {key: None for key in _SIGNOFF_FIELDS}; previous = candidate.get("signed")
        if isinstance(previous, dict) and _same_subject(candidate, previous):
            verdict = str(previous.get("verdict") or verdict); reason = str(previous.get("reason") or reason)
            fields = {key: previous.get(key) for key in _SIGNOFF_FIELDS}
        applied, message = premise_outcome(premise_of.get(name, "always"), verdict, premises)
        if message: verdict, code = applied, PREMISE_CODE; reason = f"{message}; {reason}"
        blocked = attribute_blockers(name, blockers)
        if verdict in POSITIVE_VERDICTS and blocked:
            codes = ", ".join(str(b.get("code") or b.get("check") or "preflight-blocker") for b in blocked)
            verdict, code = FAIL, BLOCKER_CODE; reason = f"Preflight blockers unresolved for {name}: {codes}; {reason}"
        parents = sorted(p for p in upstream.get(name, ()) if p in declared)
        if verdict in POSITIVE_VERDICTS and (blocked_by := [f"{p}={verdicts.get(p, 'MISSING')}" for p in parents if verdicts.get(p, "MISSING") in BLOCKING_VERDICTS | {"MISSING"}]):
            verdict, code = UNKNOWN, DEPENDENCY_CODE; reason = f"Blocked by upstream {', '.join(blocked_by)}; {reason}"
        if verdict in CITED_VERDICTS and not candidate.get("evidence_ok"):
            verdict, code = UNKNOWN, EVIDENCE_CODE; reason = f"Evidence artifacts were absent at exit; {reason}"
        if isinstance(candidate.get("envelope"), dict): verdict = weaken_verdict(verdict, candidate["envelope"])
        if verdict != FAIL_ACCEPTED: fields["accepted_by"] = fields["consequence"] = None
        if isinstance(previous, dict) and verdict != previous.get("verdict"): fields.update({k: None for k in ("approver", "approval_method", "signoff")})
        verdicts[name] = verdict
        entries[name] = {"name": name, "verdict": verdict, "reason": reason, "reason_code": code,
                         "evidence": list(candidate.get("evidence") or ()), **fields}
    result = closure(entries, declared)
    return {"gates": [entries[n] for n in declared if n in entries], "verdicts": verdicts,
            "reasons": {n: entries[n]["reason"] for n in entries}, "reason_codes": {n: entries[n]["reason_code"] for n in entries},
            "closure": result, "overall": overall(structural=bool(facts.get("structural")), closed=result["closed"],
                                                   inputs_rechecked=bool(facts.get("inputs_rechecked", True)))}

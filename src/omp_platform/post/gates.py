"""Objective evidence gates and recorded decision state. A historical Gate is never a proof by itself."""
from __future__ import annotations

import json

from ..project.manager import ProjectError, verify_live_project
from ..tx.binding import compute_preview_sha256
from ..verdicts import ADVERSE_GATE_VERDICTS, HUMAN_DECISION_VERDICTS, Verdict
from .facts import digest

GATE_IDS = ("environment", "inputs", "solve_integrity", "delivery")
_PROFILE_KEYS = ("build_id", "profile_sha256", "pyfluent_version")


def _gate(finding, *reasons, applicable="required"):
    return dict(applicability=applicable, finding=finding, reason_codes=list(reasons))


def input_gate(facts):
    if not facts.anchor["ok"]:
        return _gate("blocked", facts.anchor["error_code"])
    if not facts.anchor.get("anchored") or not facts.snapshot_pin or not facts.meta["spec_sha256"]:
        return _gate("unknown", "missing_frozen_identity")
    try:
        verify_live_project(facts, facts.anchor, observe=lambda path: facts.watch(path, project=True))
    except ProjectError as exc:
        return _gate("blocked", exc.code)
    except (ValueError, OSError):
        return _gate("blocked", "unverified_project_inputs")
    return _gate("met")


def environment_gate(facts, terminal, current=None):
    tx = next((t for t in facts.transactions if t["tx_id"] == terminal and t["outcome"] == "committed"), None)
    if not tx:
        return _gate("unknown", "missing_execution_profile")
    request = json.loads(tx["request_json"])
    context = request.get("context", {})
    profile = context.get("capabilities") or context.get("host") or {}
    if not all(profile.get(k) for k in _PROFILE_KEYS):
        return _gate("unknown", "missing_execution_profile")
    if not request.get("backend", "").startswith("pyfluent-") or not facts.snapshot_pin:
        return _gate("blocked", "unverified_backend")
    binding = dict(request, run_id=facts.meta["run_id"], layer=tx["layer"], spec_sha256=facts.meta["spec_sha256"])
    if request.get("snapshot_sha256") != facts.snapshot_pin or compute_preview_sha256(binding) != tx["preview_sha256"]:
        return _gate("blocked", "execution_profile_unbound")
    if (
        profile.get("profile_status", "matched_receipts") != "matched_receipts"
        or context.get("unverified_operations")
        or context.get("qualification_grant")
    ):
        return _gate("unknown", "operation_qualification_unverified")
    if current is not None and (
        current.get("profile_status") != "matched_receipts"
        or any(current.get(k) != profile[k] for k in _PROFILE_KEYS)
    ):
        return _gate("blocked", "live_profile_changed")
    return _gate("met")


def current_gates(facts, result):
    req = result["requirements"]
    missing = _gate("unknown", "full_replay_required")
    na = _gate("unknown", applicable="not_applicable")
    solve, delivery = missing, missing
    full = facts.depth == "full"
    terminal = result["transaction_integrity"]["terminal_tx_id"]
    if req["solve"] == "not_applicable":
        solve = na
    elif full:
        numerical = result["numerical"]["state"]
        if numerical == "rejected":
            solve = _gate("unmet", "numerical_rejected")
        elif (
            numerical == "accepted"
            and result["evidence"]["state"] == "complete"
            and terminal
            and result["transaction_integrity"]["state"] == "committed"
        ):
            solve = _gate("met")
        else:
            solve = _gate("blocked" if numerical == "blocked" else "unknown", "insufficient_evidence")
    if req["report"] != "required" and not req["figures"]:
        delivery = na
    elif full:
        publication = result["delivery"]
        delivery = (
            _gate("met")
            if publication["state"] == "complete"
            else _gate("unmet", *(publication["reason_codes"] or ["incomplete_delivery"]))
        )
    return dict(
        environment=environment_gate(facts, terminal) if full else missing,
        inputs=input_gate(facts) if full else missing,
        solve_integrity=solve,
        delivery=delivery,
    )


def apply_decisions(facts, result):
    gates = result["gates"] = current_gates(facts, result)
    required = [k for k, row in gates.items() if row["applicability"] == "required"]
    report = "delivery" in required
    basis = result["basis"]
    basis["signoff"] = digest(["decision:v1", "full", facts.meta["run_id"], required, basis["delivery" if report else "numerical"]])
    blockers = [k for k in required if gates[k]["finding"] != "met"]
    if result["scope"] not in ("full", "solve") or result["requirements"]["solve"] != "required":
        blockers.append("outside_physical_scope")
    if result["execution"]["state"] != "completed":
        blockers.append("execution_not_complete")
    if result["verification_depth"] != "full":
        blockers.append("full_replay_required")
    if facts.has_unresolved_transactions() or (facts.recovery or {}).get("halted"):
        blockers.append("unresolved_or_halted")
    if set(GATE_IDS) - {g["gate_id"] for g in facts.gates}:
        blockers.append("missing_gate_record")
    if any(g["verdict"] in ADVERSE_GATE_VERDICTS and g["gate_id"] in required for g in facts.gates):
        blockers.append("adverse_gate_record")
    decision = result["physical_signoff"] = dict(
        state="unsigned",
        validity="unverified",
        eligible=not blockers,
        reason_codes=blockers,
        historical_verdict=None,
    )
    stored = {g["gate_id"]: g for g in facts.gates}
    last = facts.decisions[-1] if facts.decisions else None
    if not last:
        old = next((g for g in facts.gates if g["verdict"] in HUMAN_DECISION_VERDICTS), None)
        if old:
            decision.update(state="unverified", historical_verdict=old["verdict"])
        return
    detail = last["detail"]
    decision.update(
        historical_verdict=detail["verdict"],
        gate_id=last["gate_id"],
        recorded_utc=last["utc"],
        reviewer=detail.get("approver"),
    )
    anchor = detail.get("signoff")
    current = stored.get(last["gate_id"], {})
    is_declined = detail["verdict"] == Verdict.FAIL_ACCEPTED.value
    if anchor is not None and not isinstance(anchor, dict):
        decision.update(state="unverified", validity="invalid")
    elif not anchor or anchor.get("basis") is None:
        decision.update(state="unverified")
    elif any(current.get(k) != detail.get(k) for k in ("approver", "verdict", "reason", "approval_method")):
        decision.update(state="unverified", validity="invalid")
    elif facts.depth != "full" or "outside_physical_scope" in blockers:
        decision.update(state="unverified")
    elif anchor.get("basis") != basis["signoff"]:
        decision.update(state="stale", validity="stale", reason_codes=[*blockers, "basis_changed"])
    elif is_declined:
        decision.update(state="declined", validity="current")
    elif blockers:
        decision.update(state="stale", validity="stale")
    else:
        decision.update(state="signed", validity="current")

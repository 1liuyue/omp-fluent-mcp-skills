"""Runtime gate planning: measured run facts in, contract-consistent verdicts out.

``GuardedFluentRun`` collects the facts of a run; the portable ``gate_projection``
kernel owns the policy that turns them into ``gates.json`` entries. This module is
the runtime adapter: it does file IO, path/hash/time checks and signoff validation,
then hands normalized facts to the kernel so the validator reaches the same verdict,
reason code, open gates and closure from the same facts.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any, Mapping, Sequence

from .evidence_io import RunArtifactStore
from .l4a_artifacts import l4a_envelope
from .signoff import validate_signoff
from .verdicts import (
    ACCEPTED_VERDICT,
    BLOCKING_VERDICTS,
    CITED_VERDICTS,
    FAIL,
    FAIL_ACCEPTED,
    PASS,
    POSITIVE_VERDICTS,
    UNKNOWN,
)

from .checks import gate_projection

PREFLIGHT_BUNDLE_REL = "derived/preflight_bundle.json"
DELIVERY_GATE = "delivery"

_EMPTY_SPEC: dict[str, Any] = {
    "verdict": UNKNOWN,
    "reason": "The wrapper produced no evidence for this declared gate.",
    "evidence": [],
    "observed": None,
    "criteria": None,
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_control(store: RunArtifactStore, name: str) -> dict[str, Any]:
    """Read one control JSON leniently; absent or broken files stay empty."""
    try:
        payload = json.loads(store.path_for(name).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _gate_entries(gates_doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    gates = gates_doc.get("gates")
    if not isinstance(gates, list):
        return []
    return [gate for gate in gates if isinstance(gate, dict) and gate.get("name")]


def gate_state(
    entries: Sequence[Mapping[str, Any]],
    *,
    declared: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Project persisted gate entries into canonical closure and overall.

    Declared gates come from ``run.json``. A legacy run that predates
    ``gates_declared`` reports the gate names it actually recorded, so its
    verdicts stay readable without inventing gates it never declared.
    """
    by_name = {str(entry["name"]): entry for entry in entries}
    names = list(by_name) if declared is None else [str(name) for name in declared if name]
    result = gate_projection.closure(by_name, names)
    return {
        "declared": names,
        "gates": [by_name[name] for name in names if name in by_name],
        "closure": result,
        "overall": gate_projection.overall(
            structural=False, closed=result["closed"], inputs_rechecked=True
        ),
    }


def overall_verdict(*, structural: bool, closed: bool, inputs_rechecked: bool = True) -> str:
    """Canonical FAIL/UNCLOSED/PASS for structural, closure and input facts."""
    return gate_projection.overall(
        structural=structural, closed=closed, inputs_rechecked=inputs_rechecked
    )


def read_gate_state(run_dir: str | Path) -> dict[str, Any]:
    """Read one run's persisted gates and project them through the kernel."""
    store = RunArtifactStore(run_dir)
    run_doc = _read_control(store, "run.json")
    gates_doc = _read_control(store, "gates.json")
    declared = run_doc.get("gates_declared")
    return gate_state(
        _gate_entries(gates_doc),
        declared=declared if isinstance(declared, list) else None,
    )


def _default_contract() -> Any:
    """Load the package gate contract from the stdlib skill kernel (one-way import)."""
    from gate_table import default_contract

    return default_contract()


def read_preflight_bundle(run_dir: str | Path) -> dict[str, Any] | None:
    """Read the one preflight bundle; absence returns None, corruption fails closed."""
    path = RunArtifactStore(run_dir).path_for(PREFLIGHT_BUNDLE_REL)
    if not path.is_file():
        return None
    try:
        bundle = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "overall_status": FAIL,
            "blockers": [{"gate": "inputs", "message": str(exc)}],
        }
    if not isinstance(bundle, dict):
        return {
            "overall_status": FAIL,
            "blockers": [{"gate": "inputs", "message": "invalid preflight bundle"}],
        }
    return bundle


def preflight_resolution(
    run_dir: str | Path,
    *,
    gates: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """One interpretation of preflight blockers and prior FAIL-ACCEPTED gates."""
    store = RunArtifactStore(run_dir)
    bundle = read_preflight_bundle(run_dir)
    if bundle is None:
        return {
            "present": False,
            "overall_status": None,
            "blockers": [],
            "unresolved_blockers": [],
            "by_gate": {},
            "accepted_gates": [],
        }
    blockers: list[dict[str, Any]] = []
    for raw in bundle.get("blockers") or []:
        if isinstance(raw, Mapping):
            blocker = dict(raw)
            blocker["gate"] = str(blocker.get("gate") or "inputs")
        else:
            blocker = {"gate": "inputs", "message": str(raw)}
        blockers.append(blocker)
    overall = str(bundle.get("overall_status") or UNKNOWN)
    if overall == FAIL and not blockers:
        blockers = [{"gate": "inputs", "message": "invalid preflight bundle"}]
    entries = (
        [entry for entry in gates if isinstance(entry, Mapping)]
        if gates is not None
        else _gate_entries(_read_control(store, "gates.json"))
    )
    accepted = sorted(
        {
            str(entry.get("name"))
            for entry in entries
            if entry.get("verdict") == FAIL_ACCEPTED
        }
    )
    accepted_set = set(accepted)
    by_gate: dict[str, list[dict[str, Any]]] = {}
    for blocker in blockers:
        by_gate.setdefault(blocker["gate"], []).append(blocker)
    unresolved = [blocker for blocker in blockers if blocker["gate"] not in accepted_set]
    return {
        "present": True,
        "overall_status": overall,
        "blockers": blockers,
        "unresolved_blockers": unresolved,
        "by_gate": by_gate,
        "accepted_gates": accepted,
    }


def preflight_blockers(run_dir: str | Path) -> list[dict[str, Any]]:
    """Return the blocker records of the run's preflight bundle, if one exists."""
    return preflight_resolution(run_dir)["blockers"]


def _signed_entries(run_dir: Path) -> dict[str, dict[str, Any]]:
    """Return prior PASS/FAIL-ACCEPTED entries whose version-bound signoff is still valid."""
    store = RunArtifactStore(run_dir)
    try:
        doc = json.loads(store.path_for("gates.json").read_text(encoding="utf-8"))
        json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    entries = doc.get("gates") if isinstance(doc, dict) else None
    signed: dict[str, dict[str, Any]] = {}
    for entry in entries or []:
        if not isinstance(entry, dict) or entry.get("verdict") not in {PASS, ACCEPTED_VERDICT}:
            continue
        if not validate_signoff(run_dir, entry):
            signed[str(entry.get("name"))] = entry
    return signed


def _facts(
    plan: Mapping[str, Mapping[str, Any]],
    *,
    declared: Sequence[str],
    run_dir: str | Path,
    contract: Any,
) -> dict[str, Any]:
    """Build the adapter-owned facts (file/hash checks) for the portable kernel."""
    base = Path(run_dir)
    store = RunArtifactStore(base)
    blockers = preflight_blockers(base)
    signed = _signed_entries(base)
    try:
        run_doc = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        run_doc = {}
    premises = dict(run_doc.get("premises") or {}) if isinstance(run_doc, dict) else {}
    names = list(declared)
    order = [n for n in contract.dependency_order if n in names]
    order += [n for n in names if n not in order]
    candidates: dict[str, dict[str, Any]] = {}
    for name in names:
        spec = plan.get(name) or _EMPTY_SPEC
        evidence = [str(rel) for rel in (spec.get("evidence") or [])]
        if name == DELIVERY_GATE:
            evidence = list(dict.fromkeys([*evidence, *gate_projection.DELIVERY_EVIDENCE]))
        present = [rel for rel in evidence if store.path_for(rel.replace("\\", "/")).is_file()]
        envelope = spec.get("envelope")
        if not isinstance(envelope, dict) and name == "wall_resolution":
            # The live wall audit writes its receipt into wall_resolution.json;
            # apply the same confidence rule as a persisted L4a wall receipt.
            read = store.read_json("derived/wall_resolution.json")
            audit = read.data.get("global_audit") if read.ok and isinstance(read.data, dict) else None
            if isinstance(audit, dict) and ("status" in audit or "confidence" in audit):
                envelope = l4a_envelope(audit)
        candidates[name] = {
            "verdict": str(spec.get("verdict") or UNKNOWN),
            "reason": str(spec.get("reason") or ""),
            "evidence": present,
            "evidence_ok": bool(present),
            "signed": signed.get(name),
            "criteria": list(spec.get("criteria") or []),
            "observed": spec.get("observed") or {"value": None, "units": "", "window": ""},
            "envelope": envelope,
        }
    return {
        "declared": names,
        "order": order,
        "premises": premises,
        "premise_of": {n: contract.gates[n].premise_id for n in names},
        "upstream": {n: [u for u in contract.upstream(n) if u in names] for n in names},
        "candidates": candidates,
        "blockers": blockers,
    }


def project_run_gates(
    plan: Mapping[str, Mapping[str, Any]],
    *,
    declared: Sequence[str],
    run_dir: str | Path,
    contract: Any = None,
    evaluated_utc: str | None = None,
) -> dict[str, Any]:
    """Project measured run facts into ``gates.json`` entries, closure and overall."""
    contract = contract if contract is not None else _default_contract()
    stamp = evaluated_utc or _utc_now()
    facts = _facts(plan, declared=declared, run_dir=run_dir, contract=contract)
    projected = gate_projection.project(facts)
    entries: list[dict[str, Any]] = []
    for gate in projected["gates"]:
        name = gate["name"]
        spec = facts["candidates"][name]
        entries.append({
            "name": name,
            "premise": facts["premise_of"][name],
            "criterion_ids": list(spec.get("criteria") or []),
            "verdict": gate["verdict"],
            "reason": gate["reason"],
            "reason_code": gate["reason_code"],
            "observed": spec["observed"],
            "evidence": gate["evidence"],
            "evaluated_utc": stamp,
            "approver": gate["approver"],
            "approval_method": gate["approval_method"],
            "accepted_by": gate["accepted_by"],
            "consequence": gate["consequence"],
            "signoff": gate["signoff"],
        })
    return {
        "gates": entries,
        "closure": projected["closure"],
        "overall": projected["overall"],
        "verdicts": projected["verdicts"],
        "reason_codes": projected["reason_codes"],
    }


def write_run_gates(
    plan: Mapping[str, Mapping[str, Any]],
    *,
    declared: Sequence[str],
    run_dir: str | Path,
    contract: Any = None,
    evaluated_utc: str | None = None,
) -> dict[str, Any]:
    """Project and persist ``gates.json`` through the single runtime gate seam."""
    projection = project_run_gates(
        plan,
        declared=declared,
        run_dir=run_dir,
        contract=contract,
        evaluated_utc=evaluated_utc,
    )
    store = RunArtifactStore(run_dir)
    gates_doc = _read_control(store, "gates.json")
    gates_doc["gates"] = projection["gates"]
    store.write_json("gates.json", gates_doc)
    return projection


def evaluate_run_gates(
    plan: Mapping[str, Mapping[str, Any]],
    *,
    declared: Sequence[str],
    run_dir: str | Path,
    contract: Any = None,
    evaluated_utc: str | None = None,
) -> list[dict[str, Any]]:
    """Thin adapter for callers that only need the projected gate entries."""
    return project_run_gates(
        plan,
        declared=declared,
        run_dir=run_dir,
        contract=contract,
        evaluated_utc=evaluated_utc,
    )["gates"]


__all__ = [
    "ACCEPTED_VERDICT",
    "BLOCKING_VERDICTS",
    "DELIVERY_GATE",
    "POSITIVE_VERDICTS",
    "PREFLIGHT_BUNDLE_REL",
    "evaluate_run_gates",
    "gate_state",
    "overall_verdict",
    "preflight_blockers",
    "preflight_resolution",
    "project_run_gates",
    "read_gate_state",
    "read_preflight_bundle",
    "write_run_gates",
]

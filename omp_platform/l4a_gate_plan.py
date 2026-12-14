"""Project persisted L4a artifacts into runtime gate-plan entries.

Every artifact is read through the one :data:`gate_projection.L4A_GATE_TABLE`
so its owner gate, canonical evidence hint, confidence weakening and L0 rollback
match the validator's projection vocabulary.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from .evidence_io import RunArtifactStore
from .l4a_projection import l4a_verdict

ROOT = Path(__file__).resolve().parents[1]
SKILL_SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

import gate_projection  # noqa: E402

_OBSERVED = {"value": None, "units": "", "window": "artifact"}
_VERDICT_RANK = {gate_projection.FAIL: 3, gate_projection.UNKNOWN: 2,
                 gate_projection.EVIDENCE_COMPLETE: 1, gate_projection.NOT_APPLICABLE: 0}


def _load(store: RunArtifactStore, relative: str) -> dict[str, Any] | None:
    path = store.path_for(relative)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def _merge(plan: dict[str, dict[str, Any]], gate: str, spec: dict[str, Any]) -> None:
    """Merge two projections of one gate: strongest verdict wins, evidence unions."""
    previous = plan.get(gate)
    if previous is None:
        plan[gate] = spec
        return
    if _VERDICT_RANK.get(spec["verdict"], 1) > _VERDICT_RANK.get(previous["verdict"], 1):
        previous["verdict"] = spec["verdict"]
    reasons = [item for item in (previous["reason"], spec["reason"]) if item]
    previous["reason"] = "; ".join(dict.fromkeys(reasons))
    previous["evidence"] = list(dict.fromkeys([*previous["evidence"], *spec["evidence"]]))
    previous["criteria"] = list(dict.fromkeys([*previous["criteria"], *spec["criteria"]]))
    previous["observed"] = previous["observed"] or spec["observed"]
    envelope = spec.get("envelope")
    old_envelope = previous.get("envelope")
    if isinstance(envelope, dict) and not isinstance(old_envelope, dict):
        previous["envelope"] = envelope


def _spec(verdict: str, reason: str, evidence: list[str],
          envelope: dict[str, Any] | None = None) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "reason": reason,
        "evidence": evidence,
        "observed": dict(_OBSERVED),
        "criteria": [],
        "envelope": envelope,
    }


def build_l4a_gate_plan(run_dir: str | Path) -> dict[str, dict[str, Any]]:
    """Return gate specs for every valid L4a artifact present in the run."""
    store = RunArtifactStore(run_dir)
    plan: dict[str, dict[str, Any]] = {}
    present: list[str] = []
    rollbacks: list[tuple[str, dict[str, Any]]] = []

    for filename, spec in gate_projection.L4A_GATE_TABLE.items():
        if spec.get("reserved"):
            continue
        relative = f"derived/{filename}"
        payload = _load(store, relative)
        if payload is None:
            continue
        present.extend([spec["evidence"], relative])
        owner = spec["gate"]
        verdict, envelope = l4a_verdict(
            payload, rollback_blocks=bool(spec["rollback_delivery"])
        )
        status = envelope["status"]
        if envelope["rollback_required"]:
            rollbacks.append((filename, envelope))
            detail = envelope["rollback_reason"] or "no reason recorded"
            reason = f"L4a artifact {filename} requires rollback to L0: {detail}."
        elif verdict == gate_projection.UNKNOWN and status == "WARN":
            reason = (
                f"L4a artifact {filename} reported status={status} with weak confidence "
                f"or sensitivity-only evidence and cannot close {owner}."
            )
        else:
            reason = f"L4a artifact {filename} reported status={status}."
        if verdict == gate_projection.EVIDENCE_COMPLETE and not store.path_for(spec["evidence"]).is_file():
            verdict = gate_projection.UNKNOWN
            reason = (
                f"L4a artifact {filename} exists but canonical evidence {spec['evidence']} "
                f"is absent; {owner} cannot close."
            )
        _merge(plan, owner, _spec(verdict, reason,
                                  list(dict.fromkeys([spec["evidence"], relative])), envelope))

    if rollbacks:
        evidence = list(dict.fromkeys([*gate_projection.DELIVERY_EVIDENCE, *present]))
        names = ", ".join(filename for filename, _ in rollbacks)
        reasons = "; ".join(env["rollback_reason"] for _, env in rollbacks if env["rollback_reason"])
        reason = (
            f"L4a rollback to L0 from {names} requires rollback or a named FAIL-ACCEPTED decision"
            + (f": {reasons}" if reasons else "")
            + "."
        )
        _merge(plan, "delivery", _spec(gate_projection.FAIL, reason, evidence))

    return plan


__all__ = ["build_l4a_gate_plan"]

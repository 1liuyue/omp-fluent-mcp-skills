"""Normalize an L4a receipt or legacy artifact into projection fields.

The one table of owner gates, evidence hints and rollback routes lives in the
portable ``gate_projection`` kernel; this module adapts a payload to the fields
that kernel needs and returns the verdict with the shared confidence rule.
"""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any, Mapping

from .verdicts import EVIDENCE_COMPLETE, FAIL, NOT_APPLICABLE, UNKNOWN

_SKILL_SCRIPTS = Path(__file__).resolve().parents[1] / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
if str(_SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SKILL_SCRIPTS))

import gate_projection  # noqa: E402


def l4a_envelope(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize a unified L4a receipt or a legacy artifact to projection fields."""
    status = str(payload.get("evidence_status") or payload.get("status") or UNKNOWN)
    confidence = payload.get("confidence")
    level = str(confidence.get("level") or "") if isinstance(confidence, dict) else ""
    sensitivity = payload.get("sensitivity")
    sensitivity_only = bool(
        (isinstance(sensitivity, dict) and sensitivity.get("sensitivity_only") is True)
        or payload.get("sensitivity_only") is True
    )
    rollback = payload.get("rollback")
    target = str(rollback.get("target") or "") if isinstance(rollback, dict) else ""
    reason = str(rollback.get("reason") or "") if isinstance(rollback, dict) else ""
    if target != "L0":
        target = str(payload.get("rollback_target") or "")
        reason = reason or str(payload.get("rollback_reason") or "")
    return {
        "status": status,
        "confidence_level": level,
        "sensitivity_only": sensitivity_only,
        "rollback_target": target,
        "rollback_reason": reason,
        "rollback_required": target == "L0",
    }


def l4a_verdict(payload: Mapping[str, Any], *, rollback_blocks: bool = False) -> tuple[str, dict[str, Any]]:
    """Project an L4a envelope to a gate verdict; an L0 rollback can force FAIL."""
    envelope = l4a_envelope(payload)
    verdict = EVIDENCE_COMPLETE if envelope["status"] in {EVIDENCE_COMPLETE, "WARN"} else envelope["status"]
    if verdict not in {EVIDENCE_COMPLETE, FAIL, UNKNOWN, NOT_APPLICABLE}:
        verdict = UNKNOWN
    if rollback_blocks and envelope["rollback_required"]:
        return FAIL, envelope
    return gate_projection.weaken_verdict(verdict, envelope), envelope


__all__ = ["l4a_envelope", "l4a_verdict"]

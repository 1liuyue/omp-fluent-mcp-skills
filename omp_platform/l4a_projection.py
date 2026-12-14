"""Project a stable L4a receipt envelope onto gate fields and a verdict.

The one table of owner gates, evidence hints and rollback routes lives in the
portable ``gate_projection`` kernel; this module reads the unified
status/confidence/sensitivity/rollback fields and returns the verdict with the
shared confidence rule. Legacy artifacts are normalized by ``l4a_artifacts``
before they reach this projection.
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
    """Project one stable L4a envelope onto the fields gate policy consumes.

    Persisted receipts reach this function through :func:`read_l4a_receipt`,
    so legacy per-file keys are already normalized by the adapter. Only the
    unified ``evidence_status`` / ``confidence`` / ``sensitivity`` / ``rollback``
    fields are read here; a live producer's plain ``status`` remains the one
    accepted fallback because it writes an in-memory audit, not a receipt.
    """
    status = str(payload.get("evidence_status") or payload.get("status") or UNKNOWN)
    confidence = payload.get("confidence")
    level = str(confidence.get("level") or "") if isinstance(confidence, dict) else ""
    sensitivity = payload.get("sensitivity")
    sensitivity_only = bool(
        isinstance(sensitivity, dict) and sensitivity.get("sensitivity_only") is True
    )
    rollback = payload.get("rollback")
    target = str(rollback.get("target") or "") if isinstance(rollback, dict) else ""
    reason = str(rollback.get("reason") or "") if isinstance(rollback, dict) else ""
    return {
        "status": status,
        "confidence_level": level,
        "sensitivity_only": sensitivity_only,
        "rollback_target": target,
        "rollback_reason": reason,
        "rollback_required": target == "L0",
    }


def l4a_call_envelope(
    receipt: Mapping[str, Any], *, call_status: str = "ok"
) -> dict[str, Any]:
    """Return the call/evidence status pair and locator for one L4a receipt.

    The pair is derived from the same stable projection the gate plan and the
    Human Summary consume, so a successful call never implies a positive
    evidence verdict.
    """
    return {
        "call_status": str(call_status),
        "evidence_status": l4a_envelope(receipt)["status"],
        "receipt_locator": receipt.get("locator"),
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


__all__ = ["l4a_call_envelope", "l4a_envelope", "l4a_verdict"]

"""Project persisted L4a artifacts into runtime gate-plan entries."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .evidence_io import RunArtifactStore
from .verdicts import EVIDENCE_COMPLETE, FAIL, NOT_APPLICABLE, UNKNOWN

_ARTIFACT_GATES = {
    "l4a_field_validation.json": "reference_consistency",
    "l4a_yplus_audit.json": "wall_resolution",
    "l4a_gci.json": "grid_independence",
    "l4a_time_step.json": "time_step_independence",
    "l4a_stationarity.json": "statistical_stationarity",
    "l4a_cross_run.json": "cross_run_comparability",
}


def _load(store: RunArtifactStore, relative: str) -> dict[str, Any] | None:
    path = store.path_for(relative)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def build_l4a_gate_plan(run_dir: str | Path) -> dict[str, dict[str, Any]]:
    """Return gate specs for every valid L4a artifact present in the run."""
    store = RunArtifactStore(run_dir)
    plan: dict[str, dict[str, Any]] = {}
    for filename, gate in _ARTIFACT_GATES.items():
        relative = f"derived/{filename}"
        payload = _load(store, relative)
        if payload is None:
            continue
        status = str(payload.get("status") or UNKNOWN)
        verdict = EVIDENCE_COMPLETE if status in {EVIDENCE_COMPLETE, "WARN"} else status
        if verdict not in {EVIDENCE_COMPLETE, FAIL, UNKNOWN, NOT_APPLICABLE}:
            verdict = UNKNOWN
        confidence = payload.get("confidence")
        confidence_level = str(confidence.get("level") or "") if isinstance(confidence, dict) else ""
        if status == "WARN" and (
            payload.get("sensitivity_only") is True
            or confidence_level in {"LOW", "INSUFFICIENT"}
        ):
            verdict = UNKNOWN
        plan[gate] = {
            "verdict": verdict,
            "reason": (
                f"L4a artifact {filename} reported status={status} and requires further evidence."
                if verdict == UNKNOWN and status == "WARN"
                else f"L4a artifact {filename} reported status={status}."
            ),
            "evidence": [relative],
            "observed": {"value": None, "units": "", "window": "artifact"},
            "criteria": [],
        }

    sensitivity = _load(store, "derived/l4a_sensitivity.json")
    if sensitivity is not None:
        relative = "derived/l4a_sensitivity.json"
        rollback = sensitivity.get("rollback_target") == "L0"
        plan["delivery"] = {
            "verdict": FAIL if rollback else EVIDENCE_COMPLETE,
            "reason": (
                "L4a sensitivity requires rollback to L0 or a named FAIL-ACCEPTED decision."
                if rollback
                else "L4a sensitivity artifact is present without an L0 rollback request."
            ),
            "evidence": [relative],
            "observed": {"value": None, "units": "", "window": "artifact"},
            "criteria": [],
        }
    return plan


__all__ = ["build_l4a_gate_plan"]

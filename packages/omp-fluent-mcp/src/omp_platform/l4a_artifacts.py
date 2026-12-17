"""Write, version, register, read and summarize L4a artifacts through one seam."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from .evidence_io import RunArtifactStore
from .human_summary import refresh_human_views
from .verdicts import EVIDENCE_COMPLETE, FAIL, NOT_APPLICABLE, UNKNOWN

from .checks import gate_projection

L4A_RECEIPT_SCHEMA_VERSION = "l4a-evidence-receipt/1"

# Keys copied from a producer's computed result into the ``metrics`` envelope
# field when the producer does not pass an explicit metrics mapping.
_RESULT_METRIC_KEYS = (
    "stats",
    "area_fraction_pct",
    "compatibility_metrics",
    "face_count",
    "area_weighted",
    "total_area",
    "max_location",
    "metrics",
)

# Artifacts that have a real L4a producer committing through this seam. Reserved
# filenames stay out of this set until a producer exists for them.
L4A_PRODUCER_ARTIFACTS = (
    "l4a_field_validation.json",
    "l4a_yplus_audit.json",
    "l4a_gci.json",
    "l4a_sensitivity.json",
)
RESERVED_L4A_ARTIFACTS = (
    "l4a_time_step.json",
    "l4a_stationarity.json",
    "l4a_cross_run.json",
)


def _warning_list(result: dict[str, Any], warnings: list[str] | str | None) -> list[str]:
    if warnings is not None:
        return [warnings] if isinstance(warnings, str) else [str(item) for item in warnings]
    raw = result.get("reasons") or result.get("reason")
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(item) for item in raw]
    return []


def _normalize_confidence(confidence: Any) -> dict[str, Any]:
    """Return a structured confidence with at least one explicit limitation."""
    if not isinstance(confidence, dict):
        return {
            "level": "INSUFFICIENT",
            "limitations": ["producer did not declare confidence"],
        }
    normalized = dict(confidence)
    normalized["level"] = str(normalized.get("level") or "INSUFFICIENT")
    limitations = normalized.get("limitations")
    if isinstance(limitations, list) and limitations:
        normalized["limitations"] = [str(item) for item in limitations]
    else:
        normalized["limitations"] = ["producer did not declare confidence limitations"]
    return normalized


def _derive_metrics(source: Mapping[str, Any], metrics: Any) -> dict[str, Any]:
    if isinstance(metrics, dict):
        return dict(metrics)
    return {key: source[key] for key in _RESULT_METRIC_KEYS if key in source}


def _normalize_sensitivity(source: Mapping[str, Any], sensitivity: Any) -> dict[str, Any]:
    payload = dict(sensitivity) if isinstance(sensitivity, dict) else {}
    if source.get("sensitivity_only") is True:
        payload["sensitivity_only"] = True
    return payload


def _envelope_receipt(
    source: Mapping[str, Any],
    *,
    kind: str,
    producer: str,
    metrics: dict[str, Any],
    thresholds: Mapping[str, Any] | None,
    warnings: list[str],
    sensitivity: dict[str, Any],
    rollback: dict[str, Any],
    provenance: dict[str, Any],
    result_version: str | None,
    locator: str | None,
) -> dict[str, Any]:
    """Apply the one canonical L4a envelope vocabulary to a producer payload."""
    receipt = dict(source)
    status = str(source.get("status") or UNKNOWN)
    receipt.update(
        {
            "schema_version": L4A_RECEIPT_SCHEMA_VERSION,
            "kind": kind,
            "producer": producer,
            "status": status,
            # Stable evidence verdict read by gate projection and Human View.
            "evidence_status": status,
            "confidence": _normalize_confidence(source.get("confidence")),
            "warnings": warnings,
            "metrics": dict(metrics),
            "thresholds": dict(thresholds or {}),
            "sensitivity": dict(sensitivity),
            "rollback": dict(rollback),
            "provenance": dict(provenance),
            "result_version": result_version,
            "locator": locator,
        }
    )
    return receipt


def build_l4a_receipt(
    result: dict[str, Any],
    *,
    kind: str,
    producer: str,
    metrics: dict[str, Any] | None = None,
    thresholds: dict[str, Any] | None = None,
    warnings: list[str] | str | None = None,
    sensitivity: dict[str, Any] | None = None,
    rollback: dict[str, Any] | None = None,
    provenance: dict[str, Any] | None = None,
    result_version: str | None = None,
    locator: str | None = None,
) -> dict[str, Any]:
    """Wrap a producer's pure computed result in the unified L4a envelope.

    Domain keys from ``result`` are preserved at the top level so existing
    gate-plan and consumer reads keep working while the envelope carries the
    common receipt vocabulary. The envelope is purely in memory: persistence is
    handled by :func:`commit_l4a_receipt`.
    """
    return _envelope_receipt(
        result,
        kind=kind,
        producer=producer,
        metrics=_derive_metrics(result, metrics),
        thresholds=thresholds,
        warnings=_warning_list(result, warnings),
        sensitivity=_normalize_sensitivity(result, sensitivity),
        rollback=dict(rollback or {}),
        provenance=dict(provenance or {}),
        result_version=result_version,
        locator=locator,
    )


def commit_l4a_receipt(
    receipt: dict[str, Any],
    run_dir: str | Path,
    filename: str,
    *,
    canonical_id: str | None = None,
    sources: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Commit one L4a receipt through the versioned Store and refresh projections.

    Valid and invalid producer results share this exact path. The target Result
    Version is computed without mutating current.json, so a rejected payload
    leaves the run's current version untouched; Store advances only after the
    artifact, outputs entry and manifest have been written.
    """
    store = RunArtifactStore(run_dir)
    locator = f"derived/{filename}"
    version = store.allocate_version(locator)
    committed = dict(receipt)
    committed["result_version"] = version
    committed["locator"] = locator
    provenance = committed.get("provenance")
    source_list = list(sources) if sources else (
        list(provenance.get("sources", ())) if isinstance(provenance, dict) else []
    )
    store.commit_artifact(
        f"derived/{filename}",
        committed,
        canonical_id=canonical_id or Path(filename).stem,
        # outputs.json only accepts schema-declared kinds; the receipt's own
        # kind stays in the payload and in the canonical manifest id.
        kind="report",
        step="validate_results",
        producer=str(committed.get("producer") or "L4a"),
        sources=source_list,
        version=version,
    )
    refresh_human_views(store.run_dir, runs_dir=store.run_dir.parent)
    return committed


def adapt_legacy_l4a_receipt(
    payload: dict[str, Any],
    filename: str,
    *,
    kind: str | None = None,
    producer: str | None = None,
    result_version: str | None = None,
) -> dict[str, Any]:
    """Map a historical L4a derived artifact onto the unified receipt shape.

    Read-only: the input mapping is copied, never rewritten on disk.
    """
    rollback = payload.get("rollback")
    if not isinstance(rollback, dict):
        target = payload.get("rollback_target")
        rollback = {"required": target == "L0", "target": target if target == "L0" else None}
    return _envelope_receipt(
        payload,
        kind=kind or Path(filename).stem,
        producer=producer or "legacy-L4a",
        metrics=_derive_metrics(payload, payload.get("metrics")),
        thresholds=payload.get("thresholds"),
        warnings=_warning_list(payload, None),
        sensitivity=_normalize_sensitivity(payload, payload.get("sensitivity")),
        rollback=dict(rollback),
        provenance=dict(payload.get("provenance") or {}),
        result_version=result_version,
        locator=f"derived/{filename}",
    )


def read_l4a_receipt(
    run_dir: str | Path,
    filename: str,
    *,
    kind: str | None = None,
    producer: str | None = None,
) -> dict[str, Any] | None:
    """Read one persisted L4a artifact as a unified receipt, adapting legacy runs.

    This never writes: historical runs stay byte-for-byte unchanged and only an
    in-memory normalized view is returned. A receipt already carrying the current
    schema is returned as persisted. Missing or unreadable artifacts return None.
    """
    store = RunArtifactStore(run_dir)
    read = store.read_json(f"derived/{filename}")
    if not read.ok or not isinstance(read.data, dict):
        return None
    payload = read.data
    if payload.get("schema_version") == L4A_RECEIPT_SCHEMA_VERSION:
        return payload
    result_version = None
    current = store.read_json("current.json")
    if current.ok and isinstance(current.data, dict):
        value = current.data.get("result_version")
        if isinstance(value, str):
            result_version = value
    return adapt_legacy_l4a_receipt(
        payload,
        filename,
        kind=kind,
        producer=producer,
        result_version=result_version,
    )


def l4a_envelope(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Project one stable L4a envelope onto the fields gate policy consumes."""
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
    """Return the call/evidence status pair and locator for one L4a receipt."""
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


_OBSERVED = {"value": None, "units": "", "window": "artifact"}
_VERDICT_RANK = {
    gate_projection.FAIL: 3,
    gate_projection.UNKNOWN: 2,
    gate_projection.EVIDENCE_COMPLETE: 1,
    gate_projection.NOT_APPLICABLE: 0,
}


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
        payload = read_l4a_receipt(store.run_dir, filename)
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


__all__ = [
    "L4A_RECEIPT_SCHEMA_VERSION",
    "L4A_PRODUCER_ARTIFACTS",
    "RESERVED_L4A_ARTIFACTS",
    "build_l4a_receipt",
    "commit_l4a_receipt",
    "adapt_legacy_l4a_receipt",
    "read_l4a_receipt",
    "l4a_envelope",
    "l4a_call_envelope",
    "l4a_verdict",
    "build_l4a_gate_plan",
]

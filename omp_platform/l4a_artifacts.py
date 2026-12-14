"""Write, version, register, read and summarize L4a artifacts through one seam."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .evidence_io import RunArtifactStore, prepare_l4a_result_version, write_derived_json
from .human_summary import write_human_summary
from .run_index import upsert_run_index
from .verdicts import UNKNOWN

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
    receipt = dict(result)
    status = str(result.get("status") or UNKNOWN)
    if metrics is None:
        metrics = {key: result[key] for key in _RESULT_METRIC_KEYS if key in result}
    confidence = _normalize_confidence(result.get("confidence"))
    receipt.update(
        {
            "schema_version": L4A_RECEIPT_SCHEMA_VERSION,
            "kind": kind,
            "producer": producer,
            "status": status,
            # The unified field name for the mechanical evidence verdict;
            # ``status`` is retained for the existing gate-projection consumers.
            "evidence_status": status,
            "confidence": confidence,
            "warnings": _warning_list(result, warnings),
            "metrics": dict(metrics),
            "thresholds": dict(thresholds or {}),
            "sensitivity": dict(sensitivity or {}),
            "rollback": dict(rollback or {}),
            "provenance": dict(provenance or {}),
            "result_version": result_version,
            "locator": locator,
        }
    )
    return receipt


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
    rewriting = store.path_for(locator).is_file()
    version = store.layout.next_version() if rewriting else store.layout.current_version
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
        kind=str(committed.get("kind") or "l4a_receipt"),
        step="validate_results",
        producer=str(committed.get("producer") or "L4a"),
        sources=source_list,
        version=version,
    )
    write_human_summary(run_dir)
    upsert_run_index(store.run_dir.parent, store.run_dir)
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
    receipt = dict(payload)
    status = str(payload.get("status") or UNKNOWN)
    metrics = payload.get("metrics")
    if not isinstance(metrics, dict):
        metrics = {key: payload[key] for key in _RESULT_METRIC_KEYS if key in payload}
    confidence = _normalize_confidence(payload.get("confidence"))
    rollback = payload.get("rollback")
    if not isinstance(rollback, dict):
        target = payload.get("rollback_target")
        rollback = {"required": target == "L0", "target": target if target == "L0" else None}
    sensitivity = payload.get("sensitivity")
    if not isinstance(sensitivity, dict):
        sensitivity = {}
    if payload.get("sensitivity_only") is True:
        sensitivity = {**sensitivity, "sensitivity_only": True}
    receipt.update(
        {
            "schema_version": L4A_RECEIPT_SCHEMA_VERSION,
            "kind": kind or Path(filename).stem,
            "producer": producer or "legacy-L4a",
            "status": status,
            "evidence_status": status,
            "confidence": confidence,
            "warnings": _warning_list(payload, None),
            "metrics": dict(metrics),
            "thresholds": dict(payload.get("thresholds") or {}),
            "sensitivity": dict(sensitivity),
            "rollback": dict(rollback),
            "provenance": dict(payload.get("provenance") or {}),
            "result_version": result_version,
            "locator": f"derived/{filename}",
        }
    )
    return receipt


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


def write_l4a_artifact(run_dir: str | Path, filename: str, payload: dict[str, Any]) -> Path:
    """Persist one L4a artifact and refresh every human-facing projection."""
    prepare_l4a_result_version(run_dir, filename)
    path = write_derived_json(run_dir, filename, payload)
    store = RunArtifactStore(run_dir)
    entry = store.register_output(
        f"derived/{filename}",
        kind="report",
        producer="L4a",
        sources=["run.json"],
        step="validate_results",
    )
    outputs_path = store.path_for("outputs.json")
    outputs_doc = json.loads(outputs_path.read_text(encoding="utf-8")) if outputs_path.is_file() else {"contract_revision": 4, "outputs": [], "figures": []}
    existing = [item for item in outputs_doc.get("outputs") or [] if isinstance(item, dict) and item.get("path") != entry["path"]]
    outputs_doc["outputs"] = [*existing, entry]
    store.write_json("outputs.json", outputs_doc)
    write_human_summary(run_dir)
    upsert_run_index(store.run_dir.parent, store.run_dir)
    return path


__all__ = [
    "L4A_RECEIPT_SCHEMA_VERSION",
    "build_l4a_receipt",
    "commit_l4a_receipt",
    "adapt_legacy_l4a_receipt",
    "read_l4a_receipt",
    "write_l4a_artifact",
]

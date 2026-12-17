"""Non-destructive, truthful audit record for legacy or light-policy runs.

Legacy runs created outside the standard/strict transaction flow can contain
real artifacts while their run.json still says ``framed`` and all gates remain
``UNKNOWN``. This module never rewrites run.json or gates.json: it observes the
existing record and writes (optionally) a sidecar ``legacy_audit.json`` that
states exactly what was declared, what exists on disk, and what was never
certified.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .evidence_io import atomic_write_json

SCHEMA = "legacy-run-audit/1"
_ARTIFACT_ROOTS = ("results", "cases", "meshes", "figures", "reports", "inputs")
_MAX_SCAN_FILES = 5000


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _base_dir(run_path: Path) -> Path:
    evidence = run_path / ".evidence"
    return evidence if evidence.is_dir() else run_path


def _scan_files(run_path: Path) -> dict[str, Any]:
    counts: dict[str, dict[str, int]] = {}
    total_files = 0
    total_bytes = 0
    truncated = False
    for name in _ARTIFACT_ROOTS:
        base = run_path / name
        if not base.is_dir():
            continue
        files = 0
        size = 0
        for root, dirs, names in os.walk(base):
            dirs[:] = [d for d in dirs if d not in {"__pycache__", ".git"}]
            for filename in names:
                if total_files >= _MAX_SCAN_FILES:
                    truncated = True
                    break
                try:
                    size += (Path(root) / filename).stat().st_size
                except OSError:
                    pass
                files += 1
                total_files += 1
            if truncated:
                break
        counts[name] = {"files": files, "bytes": size}
        total_bytes += size
    return {
        "roots": counts,
        "file_count": total_files,
        "bytes": total_bytes,
        "truncated": truncated,
        "scan_limit": _MAX_SCAN_FILES,
    }


def audit_legacy_run(run_dir: str | Path) -> dict[str, Any]:
    """Return an observed-only audit of one run without modifying its evidence."""
    run_path = Path(run_dir).expanduser().resolve()
    if not run_path.is_dir():
        raise ValueError(f"run directory does not exist: {run_path}")
    base = _base_dir(run_path)
    run_doc = _read_json(base / "run.json")
    if not isinstance(run_doc, dict):
        raise ValueError(f"run.json is missing or unreadable under {base}")
    gates_doc = _read_json(base / "gates.json")
    outputs_doc = _read_json(base / "outputs.json")
    manifest_doc = _read_json(base / "manifest.json")
    gates = gates_doc.get("gates") if isinstance(gates_doc, dict) else None
    gates = [gate for gate in gates if isinstance(gate, dict)] if isinstance(gates, list) else []
    verdicts = Counter(str(gate.get("verdict") or "UNKNOWN") for gate in gates)
    outputs = outputs_doc.get("outputs") if isinstance(outputs_doc, dict) else None
    outputs = outputs if isinstance(outputs, list) else []
    artifacts = manifest_doc.get("artifacts") if isinstance(manifest_doc, dict) else None
    artifact_count = len(artifacts) if isinstance(artifacts, dict) else 0
    policy_mode = run_doc.get("policy_mode") or "unrecorded-legacy"
    status = run_doc.get("status")
    conclusion = run_doc.get("conclusion_level")
    scan = _scan_files(run_path)

    mismatches: list[str] = []
    if policy_mode == "unrecorded-legacy":
        mismatches.append("policy_mode_unrecorded")
    non_pass = sum(count for verdict, count in verdicts.items() if verdict != "PASS")
    if gates and conclusion != "unverified" and non_pass:
        mismatches.append("conclusion_exceeds_gate_verdicts")
    if gates and set(verdicts) == {"UNKNOWN"} and conclusion != "unverified":
        mismatches.append("gates_unknown_but_conclusion_declared")
    if status == "framed" and (scan["file_count"] > 0 or outputs or artifact_count):
        mismatches.append("artifacts_present_while_status_framed")

    if policy_mode == "standard":
        record_status = "light-observed-only"
    elif policy_mode == "strict":
        record_status = "formal-declared"
    else:
        record_status = "legacy-observed-only"
    return {
        "schema_version": 1,
        "schema": SCHEMA,
        "kind": "legacy_run_audit",
        "audited_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "run_dir": str(run_path),
        "run_id": run_doc.get("run_id") or run_path.name,
        "policy_mode": policy_mode,
        "record_status": record_status,
        "declared": {
            "status": status,
            "conclusion_level": conclusion,
            "gates_declared": run_doc.get("gates_declared") or [],
            "objective": run_doc.get("objective"),
        },
        "gates": {"count": len(gates), "verdicts": dict(sorted(verdicts.items()))},
        "artifacts": {
            "outputs_entries": len(outputs),
            "manifest_artifacts": artifact_count,
            "filesystem": scan,
        },
        "verification": "unverified-observed-only",
        "mismatches": mismatches,
        "note": (
            "Non-destructive audit: declared metadata and existing artifacts are reported as-is. "
            "This record is not a gate PASS or physical validation."
        ),
    }


def write_legacy_audit(run_dir: str | Path, record: dict[str, Any]) -> Path:
    """Write the audit sidecar next to the run evidence without rewriting run.json."""
    run_path = Path(run_dir).expanduser().resolve()
    base = _base_dir(run_path)
    target = base / "legacy_audit.json"
    atomic_write_json(target, record)
    return target


__all__ = ["SCHEMA", "audit_legacy_run", "write_legacy_audit"]

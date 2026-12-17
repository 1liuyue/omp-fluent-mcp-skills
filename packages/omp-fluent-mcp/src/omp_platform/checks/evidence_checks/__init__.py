"""Shared evidence-check constants and pure validation helpers."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

def _gate_evidence_hints() -> dict[str, str]:
    from gate_table import default_contract
    hints = {}
    for name, gate in default_contract().gates.items():
        match = re.search(r"(?:derived/[\w.-]+\.json|resource_status\.json|outputs\.json)", gate.evidence)
        if match: hints[name] = match.group(0)
    return hints
GATE_EVIDENCE_HINTS = _gate_evidence_hints()
_UTC_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|z|[+-]\d{2}:?\d{2})$")
_CONTROL_FILES = {"run.json", "gates.json", "events.jsonl", "resource_status.json", "validation_receipt.json", "outputs.json", "manifest.json", "current.json"}
def evidence_dir(run_dir: Path) -> Path:
    return run_dir / ".evidence" if (run_dir / ".evidence").is_dir() else run_dir
def current_version(run_dir: Path) -> str:
    path = evidence_dir(run_dir) / "current.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        value = payload.get("result_version") if isinstance(payload, dict) else None
        return value if isinstance(value, str) and value else "v1"
    except (OSError, ValueError):
        return "v1"
def artifact_path(run_dir: Path, raw: str) -> Path:
    base = evidence_dir(run_dir)
    if base == run_dir:
        return run_dir / raw
    parts = Path(raw.replace("\\", "/")).parts
    first, rest = parts[0], parts[1:]
    if first in _CONTROL_FILES:
        return base / Path(*parts)
    if first == "derived":
        return base / current_version(run_dir) / "evidence" / Path(*rest)
    if first == "raw":
        return base / current_version(run_dir) / "receipts" / Path(*rest)
    if first == "figures":
        return run_dir / "results" / current_version(run_dir) / "figures" / Path(*rest)
    if first == "qa":
        return base / current_version(run_dir) / "qa" / Path(*rest)
    if first == "reviews":
        return base / "reviews" / Path(*rest)
    if first in {"logs", "checkpoints"}:
        return base / first / Path(*rest)
    return run_dir / Path(*parts)
def permission_grant_problems(run_doc: dict[str, Any]) -> list[str]:
    authorization = run_doc.get("authorization")
    grant = authorization.get("grant") if isinstance(authorization, dict) else None
    if not isinstance(grant, dict):
        return ["permission grant is missing"]
    problems = []
    if not isinstance(grant.get("grantor"), str) or not grant["grantor"].strip():
        problems.append("permission grant has no named human grantor")
    if grant.get("scope") not in {"read-only", "write-approved", "full-delegation"}:
        problems.append("permission grant has invalid scope")
    if grant.get("status") != "active":
        problems.append("permission grant is not active")
    objective = run_doc.get("objective") if isinstance(run_doc.get("objective"), dict) else {}
    task_hash = hashlib.sha256(str(objective.get("decision", "")).encode("utf-8")).hexdigest()
    if grant.get("task_sha256") != task_hash:
        problems.append("permission grant task hash is stale")
    if grant.get("contract_revision") != run_doc.get("contract_revision"):
        problems.append("permission grant contract revision is stale")
    return problems
def _is_absolute_path(value: str) -> bool:
    return bool(Path(value).is_absolute() or re.match(r"^[A-Za-z]:[\\/]", value) or value.startswith("\\\\"))
def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant {value!r}")
def _parse_utc(value: Any) -> datetime | None:
    if not isinstance(value, str) or not _UTC_PATTERN.match(value.strip()):
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    elif re.search(r"[+-]\d{4}$", text):
        text = text[:-5] + text[-5:-2] + ":" + text[-2:]
    try:
        stamp = datetime.fromisoformat(text)
    except ValueError:
        return None
    return stamp if stamp.tzinfo is not None else None

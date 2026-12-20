"""Scoped human permission grants for AI-driven Fluent runs."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

from .evidence_io import RunArtifactStore, resolve_run_dir, run_transaction

SCOPES = frozenset({"read-only", "write-approved", "full-delegation"})
SCOPE_CAPABILITIES = {
    "read-only": frozenset({"artifact-write"}),
    "write-approved": frozenset({"artifact-write", "mesh-write", "fluent-write"}),
    "full-delegation": frozenset({"artifact-write", "mesh-write", "fluent-write", "delegated-pass"}),
}


from ._primitives import load_run_doc as _load_run, utc_now as _utc_now


def _task_text(run_doc: dict[str, Any]) -> str:
    objective = run_doc.get("objective")
    return str(objective.get("decision", "")) if isinstance(objective, dict) else ""


def _task_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def create_grant(
    run_dir: str | Path,
    *,
    grantor: str,
    scope: str,
    task_text: str | None = None,
    grant_id: str | None = None,
    granted_utc: str | None = None,
    replace: bool = False,
) -> dict[str, Any]:
    """Create and persist one active Permission Grant for a run."""
    grantor = str(grantor).strip()
    if not grantor:
        raise ValueError("grantor must be a named human")
    if scope not in SCOPES:
        raise ValueError(f"unknown authorization scope {scope!r}; choose from {sorted(SCOPES)}")
    store = RunArtifactStore(resolve_run_dir(run_dir))
    with run_transaction(store.run_dir):
        _, run_doc = _load_run(store.run_dir)
        authorization = run_doc.setdefault("authorization", {})
        existing = authorization.get("grant") if isinstance(authorization, dict) else None
        if isinstance(existing, dict) and existing.get("status") == "active" and not replace:
            raise ValueError("an active Permission Grant already exists; revoke it before replacing")
        text = _task_text(run_doc) if task_text is None else str(task_text)
        grant = {
            "grant_id": grant_id or uuid4().hex,
            "grantor": grantor,
            "scope": scope,
            "task_sha256": _task_sha256(text),
            "contract_revision": run_doc.get("contract_revision"),
            "granted_utc": granted_utc or _utc_now(),
            "status": "active",
            "revoked_utc": None,
        }
        authorization["grant"] = grant
        store.write_json("run.json", run_doc)
    return grant


def load_grant(run_dir: str | Path) -> dict[str, Any] | None:
    _, run_doc = _load_run(run_dir)
    authorization = run_doc.get("authorization")
    grant = authorization.get("grant") if isinstance(authorization, dict) else None
    return grant if isinstance(grant, dict) else None


def validate_grant(run_doc: dict[str, Any], grant: dict[str, Any] | None = None) -> list[str]:
    """Return every reason a Permission Grant cannot authorize current actions."""
    authorization = run_doc.get("authorization")
    grant = grant or (authorization.get("grant") if isinstance(authorization, dict) else None)
    if not isinstance(grant, dict):
        return ["permission grant is missing"]
    problems: list[str] = []
    if not isinstance(grant.get("grantor"), str) or not grant["grantor"].strip():
        problems.append("permission grant has no named human grantor")
    if grant.get("scope") not in SCOPES:
        problems.append(f"permission grant has invalid scope {grant.get('scope')!r}")
    if grant.get("status") != "active":
        problems.append(f"permission grant is {grant.get('status')!r}")
    if grant.get("task_sha256") != _task_sha256(_task_text(run_doc)):
        problems.append("permission grant task hash is stale")
    if grant.get("contract_revision") != run_doc.get("contract_revision"):
        problems.append("permission grant contract revision is stale")
    return problems


def require_grant(run_dir: str | Path, capability: str) -> dict[str, Any]:
    """Require an active grant that allows one capability, or raise PermissionError."""
    _, run_doc = _load_run(run_dir)
    grant = load_grant(run_dir)
    problems = validate_grant(run_doc, grant)
    if problems:
        raise PermissionError("; ".join(problems))
    scope = grant["scope"]
    if capability not in SCOPE_CAPABILITIES[scope]:
        raise PermissionError(f"authorization scope {scope!r} does not allow {capability!r}")
    return grant


def revoke_grant(run_dir: str | Path, *, revoked_utc: str | None = None) -> dict[str, Any]:
    """Revoke the active Permission Grant immediately."""
    store = RunArtifactStore(resolve_run_dir(run_dir))
    with run_transaction(store.run_dir):
        _, run_doc = _load_run(store.run_dir)
        authorization = run_doc.get("authorization")
        grant = authorization.get("grant") if isinstance(authorization, dict) else None
        if not isinstance(grant, dict):
            raise ValueError("no Permission Grant exists")
        grant["status"] = "revoked"
        grant["revoked_utc"] = revoked_utc or _utc_now()
        run_doc["authorization"]["grant"] = grant
        store.write_json("run.json", run_doc)
    return grant

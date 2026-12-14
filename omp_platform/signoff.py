"""Version-bound gate sign-off shared by runtime planning and validation."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
from typing import Any

from .evidence_io import RunArtifactStore, resolve_run_dir
from .permission_grant import load_grant, require_grant, validate_grant

ROOT = Path(__file__).resolve().parents[1]
SKILL_SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

from evidence_checks.gates import evidence_sha256, signoff_subject, workflow_steps_sha256  # noqa: E402


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_run(run_dir: str | Path) -> tuple[RunArtifactStore, dict[str, Any]]:
    store = RunArtifactStore(resolve_run_dir(run_dir))
    run_doc = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    if not isinstance(run_doc, dict):
        raise ValueError("run.json must be an object")
    return store, run_doc


def _digests(run_dir: Path, run_doc: dict[str, Any], entry: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    inputs = sorted(
        ({"role": item.get("role"), "path": item.get("path"), "sha256": item.get("sha256")}
         for item in run_doc.get("inputs") or [] if isinstance(item, dict)),
        key=lambda item: (str(item.get("role")), str(item.get("path"))),
    )
    evidence = []
    for raw in entry.get("evidence") or []:
        evidence.append({"path": raw, "sha256": evidence_sha256(run_dir, str(raw), entry)})
    return inputs, sorted(evidence, key=lambda item: str(item["path"]))


def build_signoff(
    run_dir: str | Path,
    entry: dict[str, Any],
    *,
    approver: str | None = None,
    approval_method: str | None = None,
    accepted_by: str | None = None,
    consequence: str | None = None,
    grant_id: str | None = None,
    delegated_by: str | None = None,
    signed_utc: str | None = None,
) -> dict[str, Any]:
    """Build a signoff object bound to the current contract, inputs and evidence."""
    store, run_doc = _load_run(run_dir)
    steps_hash = workflow_steps_sha256()
    subject = signoff_subject(store.run_dir, run_doc, entry, steps_hash)
    inputs, evidence = _digests(store.run_dir, run_doc, entry)
    return {
        "subject": subject,
        "contract_revision": run_doc.get("contract_revision"),
        "steps_sha256": steps_hash,
        "input_digests": inputs,
        "evidence_digests": evidence,
        "criterion_ids": sorted(entry.get("criterion_ids") or []),
        "observed": entry.get("observed"),
        "signed_utc": signed_utc or _utc_now(),
        "approver": approver,
        "approval_method": approval_method,
        "accepted_by": accepted_by,
        "consequence": consequence,
        "grant_id": grant_id,
        "delegated_by": delegated_by,
    }


def build_delegated_pass(run_dir: str | Path, entry: dict[str, Any], *, ai_approver: str) -> dict[str, Any]:
    """Build a Delegated PASS under an active full-delegation grant."""
    grant = require_grant(run_dir, "delegated-pass")
    return build_signoff(
        run_dir,
        entry,
        approver=ai_approver,
        approval_method="delegated",
        grant_id=grant["grant_id"],
        delegated_by=grant["grantor"],
    )


def validate_signoff(run_dir: str | Path, entry: dict[str, Any]) -> list[str]:
    """Return every reason an entry's signoff is stale, incomplete or unauthorized."""
    store, run_doc = _load_run(run_dir)
    signoff = entry.get("signoff")
    if not isinstance(signoff, dict):
        return ["signoff is missing"]
    steps_hash = workflow_steps_sha256()
    expected = signoff_subject(store.run_dir, run_doc, entry, steps_hash)
    problems: list[str] = []
    if signoff.get("subject") != expected:
        problems.append("signoff subject is stale")
    if signoff.get("contract_revision") != run_doc.get("contract_revision"):
        problems.append("signoff contract revision is stale")
    if signoff.get("steps_sha256") != steps_hash:
        problems.append("signoff workflow steps hash is stale")
    if entry.get("approval_method") == "delegated":
        grant = load_grant(run_dir)
        problems.extend(validate_grant(run_doc, grant))
        if not signoff.get("grant_id") or not signoff.get("delegated_by"):
            problems.append("delegated PASS needs grant_id and delegated_by")
        elif not isinstance(grant, dict) or grant.get("grant_id") != signoff.get("grant_id") or grant.get("grantor") != signoff.get("delegated_by"):
            problems.append("delegated PASS grant does not match the active grant")
        elif grant.get("scope") != "full-delegation":
            problems.append("delegated PASS requires full-delegation")
    return problems

"""Execution-time guards for the versioned workflow-step contract."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
from typing import Any

from .evidence_io import RunArtifactStore, resolve_run_dir
from .gate_evaluator import preflight_blockers
from .permission_grant import require_grant

ROOT = Path(__file__).resolve().parents[1]
SKILL_SCRIPTS = ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

from gate_table import CONTRACT_REVISION, STEPS_PATH, default_contract  # noqa: E402


class StepRequirementError(RuntimeError):
    """Raised when a workflow step cannot start under the frozen contract."""

    def __init__(
        self,
        message: str,
        *,
        step_id: str | None = None,
        recovery_route: str = "stop",
        missing_evidence: list[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.step_id = step_id
        self.recovery_route = recovery_route
        self.missing_evidence = list(missing_evidence or [])


def _fail(step: dict[str, Any], message: str, missing: list[str] | None = None) -> None:
    raise StepRequirementError(
        message,
        step_id=str(step.get("id") or "unknown"),
        recovery_route=str(step.get("recovery") or "stop"),
        missing_evidence=missing,
    )


def _load_run(run_dir: str | Path) -> tuple[RunArtifactStore, dict[str, Any]]:
    store = RunArtifactStore(resolve_run_dir(run_dir))
    run_doc = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    if not isinstance(run_doc, dict):
        raise StepRequirementError("run.json must contain an object")
    return store, run_doc


def require_step(
    run_dir: str | Path,
    step_id: str,
    *,
    capability: str | None = None,
) -> dict[str, Any]:
    """Require the frozen contract and the evidence needed to start one step."""
    contract = default_contract()
    if step_id not in contract.steps:
        raise StepRequirementError(f"unknown workflow step {step_id!r}", step_id=step_id, recovery_route="stop")
    step = contract.steps[step_id]._asdict()
    store, run_doc = _load_run(run_dir)
    if run_doc.get("contract_revision") != CONTRACT_REVISION:
        _fail(step, f"run contract revision {run_doc.get('contract_revision')!r} is stale; current is {CONTRACT_REVISION}")
    expected_hash = hashlib.sha256(STEPS_PATH.read_bytes()).hexdigest()
    if run_doc.get("steps_sha256") != expected_hash:
        _fail(step, "run workflow-step hash is stale; create a new run")
    if capability is not None and capability not in step["mutating"]:
        _fail(step, f"step {step_id!r} does not allow capability {capability!r}")

    if step_id == "execute_solve":
        missing = [name for name in ("baseline.json", "mesh.json") if not store.path_for(f"derived/{name}").is_file()]
        if missing:
            _fail(step, f"execute_solve requires baseline evidence: {', '.join(missing)}", [f"derived/{name}" for name in missing])
        mesh = json.loads(store.path_for("derived/mesh.json").read_text(encoding="utf-8"))
        if not isinstance(mesh, dict) or mesh.get("complete") is not True:
            _fail(step, "execute_solve requires complete mesh evidence", ["derived/mesh.json"])
        bundle_path = store.path_for("derived/preflight_bundle.json")
        if not bundle_path.is_file():
            _fail(step, "execute_solve requires derived/preflight_bundle.json", ["derived/preflight_bundle.json"])
        if preflight_blockers(store.run_dir):
            _fail(step, "execute_solve requires a preflight bundle without blockers", ["derived/preflight_bundle.json"])

    if step["approval"] == "write-grant" and capability is not None:
        try:
            require_grant(store.run_dir, capability)
        except PermissionError as exc:
            _fail(step, str(exc), ["authorization.grant"])
    return step


__all__ = ["StepRequirementError", "require_step"]

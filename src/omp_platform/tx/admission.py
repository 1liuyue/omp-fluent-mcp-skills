"""Autonomous task preflight & execution readiness checks.

Verifies frozen snapshot integrity, immutable inputs, resource limits, emergency stops,
and unresolved transactions without requiring human out-of-band grant activation.
"""
from __future__ import annotations

from ..project.manager import verify_live_project
from ..store import RunStore, RunStoreError
from ..verdicts import Verdict
from .permissions import NON_EXECUTING_SCOPES, compute_required_actions, required_solve_actions
from .qualification import evaluate_operations

TASK_SCOPES = ("full", "mesh", "solve", "deliver", *NON_EXECUTING_SCOPES)


def needs_solver_trial(store: RunStore, spec: dict, matrix: dict) -> bool:
    """Compile against the same selected source and area bindings as a live preview."""
    from .binding import compile_bound_plan

    key = "regional_setup" if spec.get("execution") == "regional_setup" else "solve_spec"
    plan = compile_bound_plan(store, spec, {key: True})
    return evaluate_operations(plan, matrix, dimension=spec["source"]["dimension"]).trial


def execution_actions(spec, scope, *, control=False):
    """Derive required actions for the frozen task scope."""
    if scope in NON_EXECUTING_SCOPES:
        return []
    point = spec.get("study_point") or {}
    initial_mesh = scope is None and "mesh" in spec and not point
    scope = scope or "full"
    actions = ["deliver"] if control else compute_required_actions(spec, include_report=not initial_mesh)
    if point.get("parent_id") and "mesh" in actions:
        actions.remove("mesh")
    if scope != "full" and (scope not in ("mesh", "solve", "deliver") or scope not in actions):
        raise RunStoreError("operation_outside_task")
    if scope == "mesh":
        return ["mesh", "qualify"]
    if scope == "deliver":
        return ["deliver"]
    if scope == "solve":
        actions = required_solve_actions(spec, delivery=True)
    if point and "qualify" not in actions:
        actions.insert(1 if "solve" in actions else 0, "qualify")
    return actions


def evaluate_admission(store: RunStore, operation: str | None, *, matrix) -> dict:
    """Read-only preflight: verify frozen snapshot, inputs, stops, mesh handoff, and budgets."""
    run = store.run_dir
    project = run.parent.parent
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    spec = anchor["spec"]
    if (
        spec.get("schema_version") not in (2, 3)
        or anchor["memory_project_slug"] not in (None, project.name)
        or not (spec.get("mesh") or spec.get("solution") or spec.get("execution") == "regional_setup")
    ):
        raise RunStoreError("frozen_simulation_task_required")
    job = store.get_kv("solve_job")
    scope = operation or ("solve" if job else "full")
    if scope in NON_EXECUTING_SCOPES:
        return dict(task_scope=scope, actions=[])
    if store.has_unresolved_transactions() or (store.get_recovery_state() or {}).get("halted"):
        raise RunStoreError("unresolved_or_halted")
    store.require_task_not_stopped(anchor)
    if spec["schema_version"] == 3:
        from ..studies.regional_study import regional_execution_pin

        regional_execution_pin(store)
    control = bool(store.get_kv("study"))
    point = spec.get("study_point")
    if control or point:
        from ..studies.members import member_identity

        member_identity(store, anchor, required=True)
    if control:
        from ..studies.study import load

        load(store)
    if point:
        from ..studies.study import validate_binding

        validate_binding(store, point)
    actions = execution_actions(spec, scope if job else operation, control=control)
    mesh_tx = None
    if not control and scope in ("solve", "deliver") and "mesh" in spec and not (point or {}).get("parent_id"):
        from ..meshing.binding import audit_mesh_receipt

        handoff = audit_mesh_receipt(store, spec)
        if handoff["verdict"] != Verdict.EVIDENCE_COMPLETE.value:
            raise RunStoreError("mesh_handoff_required:" + handoff["reason"])
        mesh_tx = handoff["tx_id"]
    limits = spec["resource_limits"]
    if not limits.get("max_wall_seconds") or not limits.get("min_free_disk_gb"):
        raise RunStoreError("missing_resource_limits")
    if scope != "deliver" and store.native_check_usage(task=True)["wall_seconds"] >= limits["max_wall_seconds"]:
        raise RunStoreError("wall_time_exhausted")
    if "solve" in actions and "mesh" not in actions:
        if needs_solver_trial(store, spec, matrix(spec["source"]["dimension"])) and "qualify" not in actions:
            actions.append("qualify")
    return dict(snapshot_sha256=anchor["snapshot_file_sha256"], task_scope=scope, actions=actions, mesh_tx=mesh_tx)


def admit_task(
    store: RunStore,
    operation: str | None = None,
    *,
    matrix,
    check_only: bool = False,
    verify_selection=None,
) -> dict:
    """Autonomous task readiness check. Never requires human out-of-band approval."""
    plan = evaluate_admission(store, operation, matrix=matrix)
    scope = plan["task_scope"]
    if not plan["actions"]:
        return dict(status="read-only", task_scope=scope, allow_actions=[], grant_id=None, reused=False)
    from contextlib import nullcontext
    from ..store._coordination import execution_fence

    with (nullcontext() if check_only else execution_fence()):
        anchor = store.verify_spec_snapshot_integrity()
        store.require_task_not_stopped(anchor)
        if verify_selection is not None:
            verify_selection()
        budget = store.task_usage() if scope == "deliver" else store.check_execution_start()
    return dict(
        status="eligible" if check_only else "active",
        mode="autonomous",
        grant_id="autonomous",
        scope="autonomous",
        approval_method="autonomous",
        task_scope=scope,
        allow_actions=plan["actions"],
        reused=True,
        budget=budget,
    )

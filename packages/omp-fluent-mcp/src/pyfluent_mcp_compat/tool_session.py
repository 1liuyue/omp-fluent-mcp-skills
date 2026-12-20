"""Session transfer, journal and resilient-mode tools.

Capture/checkpoint/status/events are host artifact/recovery operations and stay
outside the Fluent Write authorization path (an optional run_dir records an
evidence receipt). ``case_snapshot(apply)`` and state-changing resilient
actions are Fluent Writes and are routed through the canonical Approved
Transaction before any backend mutation.
"""
from __future__ import annotations

from typing import Any, Literal

from .error_receipt import error_envelope, recovery_directive
from .receipts import persist_measurement
from .tool_transaction import (
    ApprovedTransactionRequest,
    action_target,
    execute_approved_transaction,
)

_RESILIENT_WRITE_ACTIONS = frozenset({"rollback", "undo", "redo", "disable"})
_RESILIENT_ARTIFACT_ACTIONS = frozenset(
    {"status", "checkpoint", "wait_for_standbys", "events", "journal"}
)


def _with_optional_receipt(
    result: dict[str, Any], *, run_dir: str | None, tool: str
) -> dict[str, Any]:
    if not run_dir or result.get("status") != "ok":
        return result
    return persist_measurement(run_dir, tool, result)


def _merge_action_transaction(
    payload: dict[str, Any],
    action_result: Any,
    *,
    action: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if payload.get("status") != "ok":
        return payload
    merged = dict(action_result) if isinstance(action_result, dict) else {}
    merged.update(payload)
    merged.setdefault("action", action)
    if extra:
        for key, value in extra.items():
            if value is not None:
                merged.setdefault(key, value)
    return merged


async def case_snapshot_tool(
    backend: Any,
    *,
    action: Literal["capture", "apply"],
    out_file: str | None = None,
    case_file: str | None = None,
    include_mesh: bool = True,
    overwrite: bool = False,
    run_dir: str | None = None,
    step_id: str | None = None,
    capability: str | None = None,
    idempotency_key: str | None = None,
    expected_readback: dict[str, Any] | None = None,
    verification_probe: dict[str, Any] | None = None,
    verify_iters: int = 0,
    monitor_sets: list[str] | None = None,
    rollback_on: list[str] | None = None,
    write_scope: str = "case",
    snapshot_dir: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Capture the current setup or apply a saved snapshot via Approved Transaction."""
    verb = str(action or "").strip().lower()
    if verb == "capture":
        if not out_file:
            return error_envelope(
                error_code="invalid_arguments",
                message="capture requires out_file",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        result = await backend.capture_snapshot(
            out_file=out_file, overwrite=overwrite
        )
        return _with_optional_receipt(
            result, run_dir=run_dir, tool="case_snapshot"
        )
    if verb == "apply":
        if not case_file:
            return error_envelope(
                error_code="invalid_arguments",
                message="apply requires case_file",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        target = action_target(
            "case_snapshot",
            "apply",
            case_file=str(case_file),
            include_mesh=bool(include_mesh),
        )
        outcome = await execute_approved_transaction(
            ApprovedTransactionRequest(
                backend=backend,
                action="case_snapshot_apply",
                apply_callable=lambda: backend.apply_snapshot(
                    case_file=case_file, include_mesh=include_mesh
                ),
                target=target,
                reason=reason or "case_snapshot apply",
                run_dir=run_dir,
                step_id=step_id,
                capability=capability,
                idempotency_key=idempotency_key,
                expected_readback=expected_readback,
                verification_probe=verification_probe,
                verify_iters=verify_iters,
                monitor_sets=monitor_sets,
                rollback_on=rollback_on,
                write_scope=write_scope,
                snapshot_dir=snapshot_dir,
            )
        )
        payload, action_result = outcome.payload, outcome.action_result
        return _merge_action_transaction(
            payload,
            action_result,
            action="apply",
            extra={
                "case_file": case_file,
                "include_mesh": bool(include_mesh),
            },
        )
    return error_envelope(
        error_code="invalid_arguments",
        message="action must be capture or apply",
        error_class="precondition",
        recovery=recovery_directive("fix_arguments"),
    )


async def journal_control_tool(
    backend: Any,
    *,
    action: Literal["start", "stop", "status"],
    file_name: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Start, stop or inspect the session Python journal (host/session operation)."""
    return await backend.journal_control(
        action=action, file_name=file_name, overwrite=overwrite
    )


async def resilient_control_tool(
    backend: Any,
    *,
    action: Literal[
        "status",
        "checkpoint",
        "rollback",
        "undo",
        "redo",
        "wait_for_standbys",
        "events",
        "disable",
    ],
    name: str | None = None,
    timeout: float | None = None,
    clear_events: bool = False,
    resync: bool = False,
    run_dir: str | None = None,
    step_id: str | None = None,
    capability: str | None = None,
    idempotency_key: str | None = None,
    expected_readback: dict[str, Any] | None = None,
    verification_probe: dict[str, Any] | None = None,
    verify_iters: int = 0,
    monitor_sets: list[str] | None = None,
    rollback_on: list[str] | None = None,
    write_scope: str | None = None,
    snapshot_dir: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Inspect/control resilient mode; state-changing actions use Approved Transaction."""
    verb = str(action or "").strip().lower()
    if verb in _RESILIENT_WRITE_ACTIONS:
        scope = write_scope or ("settings" if verb == "disable" else "solution")
        target = action_target(
            "resilient_control",
            verb,
            name=name,
            timeout=timeout,
            clear_events=bool(clear_events),
            resync=bool(resync),
        )
        outcome = await execute_approved_transaction(
            ApprovedTransactionRequest(
                backend=backend,
                action=f"resilient_{verb}",
                apply_callable=lambda: backend.resilient_control(
                    action=verb,
                    name=name,
                ),
                target=target,
                reason=reason or f"resilient_control {verb}",
                run_dir=run_dir,
                step_id=step_id,
                capability=capability,
                idempotency_key=idempotency_key,
                expected_readback=expected_readback,
                verification_probe=verification_probe,
                verify_iters=verify_iters,
                monitor_sets=monitor_sets,
                rollback_on=rollback_on,
                write_scope=scope,
                snapshot_dir=snapshot_dir,
            )
        )
        payload, action_result = outcome.payload, outcome.action_result
        return _merge_action_transaction(
            payload,
            action_result,
            action=verb,
            extra={"name": name},
        )
    if verb not in _RESILIENT_ARTIFACT_ACTIONS:
        return error_envelope(
            error_code="invalid_arguments",
            message=(
                "action must be status, checkpoint, rollback, undo, redo, "
                "wait_for_standbys, events, journal or disable"
            ),
            error_class="precondition",
            recovery=recovery_directive(
                "fix_arguments",
                hint="use an allowed resilient_control action",
            ),
            allowed_actions=sorted(
                _RESILIENT_ARTIFACT_ACTIONS | _RESILIENT_WRITE_ACTIONS
            ),
        )
    result = await backend.resilient_control(
        action=verb,
        name=name,
        timeout=timeout,
        clear_events=clear_events,
        resync=resync,
    )
    return _with_optional_receipt(
        result, run_dir=run_dir, tool="resilient_control"
    )


__all__ = ["case_snapshot_tool", "journal_control_tool", "resilient_control_tool"]

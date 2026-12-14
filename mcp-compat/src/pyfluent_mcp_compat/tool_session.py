"""Session transfer, journal and resilient-mode tools."""
from __future__ import annotations

from typing import Any, Literal

from .error_receipt import error_envelope, recovery_directive


async def case_snapshot_tool(
    backend: Any,
    *,
    action: Literal["capture", "apply"],
    out_file: str | None = None,
    case_file: str | None = None,
    include_mesh: bool = True,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Capture the current setup to a case file or apply a saved snapshot."""
    verb = str(action or "").strip().lower()
    if verb == "capture":
        if not out_file:
            return error_envelope(
                error_code="invalid_arguments",
                message="capture requires out_file",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        return await backend.capture_snapshot(out_file=out_file, overwrite=overwrite)
    if verb == "apply":
        if not case_file:
            return error_envelope(
                error_code="invalid_arguments",
                message="apply requires case_file",
                error_class="precondition",
                recovery=recovery_directive("fix_arguments"),
            )
        return await backend.apply_snapshot(
            case_file=case_file, include_mesh=include_mesh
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
    """Start, stop or inspect the session Python journal."""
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
    resync: bool = True,
) -> dict[str, Any]:
    """Inspect or control resilient mode on the current solver."""
    return await backend.resilient_control(
        action=action,
        name=name,
        timeout=timeout,
        clear_events=clear_events,
        resync=resync,
    )


__all__ = ["case_snapshot_tool", "journal_control_tool", "resilient_control_tool"]

"""Meshing workflow status and irreversible meshing-to-solver transition."""
from __future__ import annotations

from typing import Any


async def meshing_status_tool(
    backend: Any,
    *,
    include_task_state: bool = True,
    include_children: bool = True,
) -> dict[str, Any]:
    """Return the open meshing workflow, tasks (with compound children) and bounded task state."""
    return await backend.meshing_status(
        include_task_state=include_task_state,
        include_children=include_children,
    )


async def switch_to_solver_tool(backend: Any) -> dict[str, Any]:
    """Switch a meshing session to solver mode and adopt the returned solver."""
    return await backend.switch_to_solver()


__all__ = ["meshing_status_tool", "switch_to_solver_tool"]

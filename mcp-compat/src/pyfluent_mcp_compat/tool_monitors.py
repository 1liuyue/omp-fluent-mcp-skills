"""Live monitor tail reads and bounded solve interruption."""
from __future__ import annotations

from typing import Any

from .receipts import persist_measurement


async def get_monitors_tool(
    backend: Any,
    *,
    monitor_sets: list[str] | None = None,
    tail: int = 50,
    include_residuals: bool = True,
    receipt_run_dir: str | None = None,
) -> dict[str, Any]:
    """Read bounded monitor tails; safe while a solve is running."""
    result = await backend.get_monitors(
        monitor_sets=monitor_sets,
        tail=tail,
        include_residuals=include_residuals,
    )
    if receipt_run_dir and result.get("status") == "ok":
        return persist_measurement(receipt_run_dir, "get_monitors", result)
    return result


async def interrupt_solver_tool(
    backend: Any,
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    """Interrupt the running solve command without waiting behind its guard."""
    return await backend.interrupt_solver(reason=reason)


__all__ = ["get_monitors_tool", "interrupt_solver_tool"]

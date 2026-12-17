"""Settings metadata, active-child/command and exposure-level tools."""
from __future__ import annotations

from typing import Any, Literal

from .error_receipt import error_envelope, recovery_directive


async def settings_outline_tool(
    backend: Any,
    *,
    paths: list[str],
    include_state: bool = False,
    include_print_state: bool = False,
    max_items: int = 200,
) -> dict[str, Any]:
    """Return active children/commands, exposure level and metadata for paths."""
    if not paths:
        return error_envelope(
            error_code="invalid_arguments",
            message="paths must contain at least one settings path",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
        )
    return await backend.settings_outline(
        paths=paths,
        include_state=include_state,
        include_print_state=include_print_state,
        max_items=max_items,
    )


async def set_exposure_level_tool(
    backend: Any,
    *,
    level: Literal["stable", "beta", "alpha"],
) -> dict[str, Any]:
    """Set the session-scoped exposure level (stable, beta or alpha)."""
    return await backend.set_exposure_level(level=level)


__all__ = ["set_exposure_level_tool", "settings_outline_tool"]

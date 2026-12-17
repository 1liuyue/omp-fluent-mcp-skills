"""Read-only parametric-study inspection."""
from __future__ import annotations

from typing import Any


async def describe_parametric_study_tool(
    backend: Any,
    *,
    study: str | None = None,
    include_inputs: bool = False,
    include_outputs: bool = False,
) -> dict[str, Any]:
    """Describe parametric studies, design points and optional input/output values."""
    return await backend.describe_parametric_study(
        study=study,
        include_inputs=include_inputs,
        include_outputs=include_outputs,
    )


__all__ = ["describe_parametric_study_tool"]

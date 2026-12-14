"""Preflight checks for paths handed to Fluent commands.

Fluent's ``cx-expand-filename`` treats ``%`` as a format specifier. A literal
``%`` in a case, project or journal path can make Fluent create or look for a
different directory than the caller requested. Reject it before execution.
"""
from __future__ import annotations

from typing import Any

from .error_receipt import error_envelope, recovery_directive


def fluent_path_error(path: Any, *, role: str) -> dict[str, Any] | None:
    """Return a structured error when ``path`` contains a Fluent format specifier."""
    text = str(path or "")
    if "%" not in text:
        return None
    next_step = (
        "copy the case/project/journal to a path without '%' "
        "(for example under the run directory with a safe basename) and retry"
    )
    return error_envelope(
        error_code="invalid_fluent_path",
        message=(
            f"{role} contains '%' which Fluent expands as a format specifier: {text}"
        ),
        error_class="precondition",
        recovery=recovery_directive("fix_arguments", hint=next_step),
        role=role,
        path=text,
        next_step=next_step,
    )


__all__ = ["fluent_path_error"]

"""Meshing workflow reuse and conflict guards for CompatPyFluentBackend."""
from __future__ import annotations

import ast
import logging
from typing import Any

from .contracts import (
    _WORKFLOW_METHODS,
    _calls_attr,
    _calls_with_arguments,
    _workflow_matches,
)

logger = logging.getLogger(__name__)


def workflow_conflict_result(solver: Any, tree: ast.AST) -> Any | None:
    existing = getattr(solver, "_current_workflow", None)
    if existing is None:
        return None
    from ansys.fluent.mcp.common.models import RunCodeResult

    for method_name in _WORKFLOW_METHODS:
        if _calls_attr(tree, method_name) and not _workflow_matches(existing, method_name):
            return RunCodeResult(
                status="error",
                error_code="workflow_conflict",
                message=(
                    f"{method_name}() would replace the open {type(existing).__name__}. "
                    "Use session._current_workflow."
                ),
            )
    return None


def workflow_reuse_arguments_result(solver: Any, tree: ast.AST) -> Any | None:
    existing = getattr(solver, "_current_workflow", None)
    if existing is None:
        return None
    from ansys.fluent.mcp.common.models import RunCodeResult

    for method_name in _WORKFLOW_METHODS:
        if _calls_with_arguments(tree, method_name) and _workflow_matches(existing, method_name):
            return RunCodeResult(
                status="error",
                error_code="workflow_reuse_arguments",
                message=(
                    f"{method_name}() arguments were not applied; "
                    f"the open {type(existing).__name__} was kept. "
                    "Use session._current_workflow."
                ),
            )
    return None


def arm_workflow_reuse(backend: Any, solver: Any, method_name: str) -> bool:
    current = getattr(solver, method_name, None)
    if not callable(current) or getattr(current, "_compat_wrapped", False):
        return True

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        existing = getattr(solver, "_current_workflow", None)
        if existing is not None:
            if not _workflow_matches(existing, method_name):
                raise RuntimeError(
                    f"{method_name}() would replace the open {type(existing).__name__}. "
                    "Use session._current_workflow."
                )
            if args or kwargs:
                raise RuntimeError(
                    f"{method_name}() arguments were not applied; "
                    f"the open {type(existing).__name__} was kept. "
                    "Use session._current_workflow."
                )
            backend._call_notes.append(
                f"{method_name}() returned the open workflow; "
                "calling it again would reinitialize and clear task arguments."
            )
            return existing
        return current(*args, **kwargs)

    wrapped._compat_wrapped = True  # type: ignore[attr-defined]
    try:
        setattr(solver, method_name, wrapped)
    except Exception:  # noqa: BLE001
        logger.debug("could not wrap %s", method_name, exc_info=True)
        return False
    return True

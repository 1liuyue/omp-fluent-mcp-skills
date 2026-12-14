"""MCP adapters for manifest-backed artifact list/show/export views."""
from __future__ import annotations

from typing import Any

from .error_receipt import error_envelope, recovery_directive
from .sop_tools import ensure_workspace_on_path

ensure_workspace_on_path()
from omp_platform.artifact_views import (  # noqa: E402
    export_artifact as _export_artifact,
    list_artifacts as _list_artifacts,
    show_artifact as _show_artifact,
)


async def list_artifacts_tool(
    run_dir: str,
    *,
    step: str | None = None,
    result_version: str | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    """List artifact metadata without reading artifact contents."""
    try:
        return _list_artifacts(run_dir, step=step, result_version=result_version, kind=kind)
    except (OSError, ValueError) as exc:
        return error_envelope(
            error_code="artifact_list_failed",
            message=str(exc),
            error_class="precondition" if isinstance(exc, ValueError) else "internal",
            recovery=recovery_directive(
                "fix_arguments" if isinstance(exc, ValueError) else "retry",
                retryable=not isinstance(exc, ValueError),
            ),
        )


async def show_artifact_tool(
    run_dir: str,
    path: str,
    *,
    max_bytes: int = 65536,
) -> dict[str, Any]:
    """Show a bounded text preview or metadata for one in-run artifact."""
    try:
        return _show_artifact(run_dir, path, max_bytes=max_bytes)
    except (OSError, ValueError) as exc:
        return error_envelope(
            error_code="artifact_show_failed",
            message=str(exc),
            error_class="precondition" if isinstance(exc, ValueError) else "internal",
            recovery=recovery_directive(
                "fix_arguments" if isinstance(exc, ValueError) else "retry",
                retryable=not isinstance(exc, ValueError),
            ),
        )


async def export_artifact_tool(
    run_dir: str,
    path: str,
    destination: str,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Export one in-run artifact to a destination outside the run."""
    try:
        return _export_artifact(run_dir, path, destination, overwrite=overwrite)
    except (OSError, ValueError) as exc:
        return error_envelope(
            error_code="artifact_export_failed",
            message=str(exc),
            error_class="precondition" if isinstance(exc, ValueError) else "internal",
            recovery=recovery_directive(
                "fix_arguments" if isinstance(exc, ValueError) else "retry",
                retryable=not isinstance(exc, ValueError),
            ),
        )


__all__ = ["export_artifact_tool", "list_artifacts_tool", "show_artifact_tool"]

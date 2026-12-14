"""MCP adapter for the bounded convergence recovery state machine."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

from .error_receipt import error_envelope, recovery_directive
from .sop_tools import ensure_workspace_on_path

ensure_workspace_on_path()
ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from recovery_state_machine import evaluate_recovery_step  # noqa: E402
from omp_platform.permission_grant import require_grant  # noqa: E402


async def evaluate_recovery_tool(
    run_dir: str,
    transcript_path: str,
    *,
    last_checkpoint: str | None = None,
    current_iter: int | None = None,
    current_urf_p: float = 0.30,
    current_urf_m: float = 0.70,
    current_dt_s: float | None = None,
    checkpoint_continuity: float | None = None,
    continuity_target: float = 1e-4,
    max_attempts: int = 3,
    dry_run: bool = True,
    write_plan: bool = True,
) -> dict[str, Any]:
    """Evaluate one bounded recovery step; never applies a solver mutation directly."""
    if not Path(transcript_path).expanduser().is_file():
        return error_envelope(
            error_code="input_missing",
            message=f"transcript not found: {transcript_path}",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
        )
    if not 1 <= int(max_attempts) <= 10:
        return error_envelope(
            error_code="invalid_arguments",
            message="max_attempts must be between 1 and 10",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
        )
    try:
        if not dry_run:
            require_grant(run_dir, "fluent-write")
        result = evaluate_recovery_step(
            Path(run_dir),
            Path(transcript_path),
            last_checkpoint=last_checkpoint,
            current_iter=current_iter,
            current_urf_p=current_urf_p,
            current_urf_m=current_urf_m,
            current_dt_s=current_dt_s,
            checkpoint_continuity=checkpoint_continuity,
            continuity_target=continuity_target,
            max_attempts=int(max_attempts),
            dry_run=bool(dry_run),
            write_plan=bool(write_plan),
        )
    except (OSError, ValueError, PermissionError) as exc:
        denied = isinstance(exc, PermissionError)
        return error_envelope(
            error_code="recovery_failed",
            message=str(exc),
            error_class="permission" if denied else "internal",
            recovery=recovery_directive(
                "escalate_human" if denied else "retry",
                retryable=not denied,
            ),
            details={
                "diagnostic": {
                    "exception": type(exc).__name__,
                    "message": str(exc),
                }
            },
        )
    return {"status": "ok", **result}


__all__ = ["evaluate_recovery_tool"]

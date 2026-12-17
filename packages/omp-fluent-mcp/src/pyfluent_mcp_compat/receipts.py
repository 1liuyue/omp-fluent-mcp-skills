"""Commit operation and measurement receipts through the Evidence Store.

A receipt that belongs to a run is versioned and registered in the run's
manifest and outputs index by ``RunArtifactStore.commit_receipt``. A receipt
with no run — or one whose working directory is a legacy run, which stays
read-only — goes to the explicitly ephemeral receipt home and never enters
formal run evidence.
"""
from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from .error_receipt import error_envelope, recovery_directive


def _evidence_io() -> Any:
    """Import the runtime Evidence Store without a hard package dependency."""
    pkg_root = Path(__file__).resolve().parents[1]
    if str(pkg_root) not in sys.path:
        sys.path.insert(0, str(pkg_root))
    from omp_platform import evidence_io

    return evidence_io


def persist_operation_receipt(
    directory: str | Path | None,
    tool: str,
    payload: dict[str, Any],
) -> str:
    """Commit one operation receipt and return the path to report to the caller.

    ``directory`` is the solver working directory. When it lies inside a current
    run the receipt lands in that run's versioned receipts and manifest; without
    a run, or inside a legacy run, the receipt is explicitly ephemeral so
    historical evidence is never rewritten.
    """
    evidence = _evidence_io()
    run_root = evidence.find_run_root(directory) if directory is not None else None
    if run_root is not None:
        store = evidence.RunArtifactStore(run_root)
        if not store.legacy:
            committed = store.commit_receipt(
                payload, tool=tool, producer=tool, step="operation"
            )
            return str(run_root / committed["path"])
    committed = evidence.commit_ephemeral_receipt(payload, tool=tool)
    return str(committed["path"])


def persist_measurement(run_dir: str | None, tool: str, result: dict[str, Any]) -> dict[str, Any]:
    """Commit a measurement receipt, or an explicitly ephemeral one without a run."""
    evidence = _evidence_io()
    try:
        if run_dir is None:
            committed = evidence.commit_ephemeral_receipt(result, tool=tool)
            return {
                **result,
                "receipt": committed["path"],
                "receipt_id": committed["receipt_id"],
                "ephemeral": True,
            }
        directory = Path(run_dir).expanduser().resolve()
        if not (
            (directory / ".evidence" / "run.json").is_file()
            or (directory / "run.json").is_file()
        ):
            raise ValueError("receipt_run_dir must name a run directory containing run.json")
        committed = evidence.RunArtifactStore(directory).commit_receipt(
            result,
            tool=tool,
            producer=tool,
            step="measurement",
        )
    except evidence.ReceiptConflictError as exc:
        base = dict(exc.error)
        code = str(base.pop("error_code", None) or "receipt_conflict")
        message = str(base.pop("message", None) or exc)
        base.pop("status", None)
        return error_envelope(
            error_code=code,
            message=message,
            error_class="integrity",
            recovery=recovery_directive(
                "rollback",
                hint="inspect the existing receipt and run layout before retrying",
            ),
            **base,
        )
    except (OSError, ValueError) as exc:
        return error_envelope(
            error_code="receipt_write_failed",
            message=str(exc),
            error_class="output",
            recovery=recovery_directive(
                "fix_arguments",
                hint="provide a current run directory with a writable Evidence Store",
            ),
        )
    return {
        **result,
        "receipt": committed["path"],
        "receipt_id": committed["receipt_id"],
        "ephemeral": False,
    }

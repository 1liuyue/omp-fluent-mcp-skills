"""Write one immutable JSON receipt per operation into a run directory.

Measurement receipts go through ``RunArtifactStore.commit_receipt``; solver
operation receipts retain the append-only stdlib writer so solve scripts can
import this module without Fluent.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .error_receipt import error_envelope, recovery_directive

_UNSAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def write_receipt(directory: Path | str, tool: str, payload: dict[str, Any]) -> Path:
    """Create ``<directory>/receipts/<utc>-<seq>-<tool>.json``; never overwrite.

    Exclusive creation retries the next sequence number, so concurrent writers
    and repeated tools in the same second both keep every receipt.
    """
    folder = Path(directory) / "receipts"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    body = json.dumps({**payload, "tool": tool}, ensure_ascii=False, indent=2, allow_nan=False)
    safe = _UNSAFE.sub("-", tool)
    for seq in range(1000):
        target = folder / f"{stamp}-{seq:03d}-{safe}.json"
        try:
            with open(target, "x", encoding="utf-8") as handle:
                handle.write(body)
        except FileExistsError:
            continue
        return target
    raise FileExistsError(f"no free receipt name under {folder} for {stamp}")


def fallback_directory() -> Path:
    """Process-private receipt home when no run directory is known."""
    import tempfile

    return Path(tempfile.gettempdir()) / f"omp-pyfluent-mcp-{os.getpid()}"


def persist_measurement(run_dir: str | None, tool: str, result: dict[str, Any]) -> dict[str, Any]:
    """Commit a measurement receipt, or an explicitly ephemeral one without a run."""
    root = Path(__file__).resolve().parents[3]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from omp_platform.evidence_io import (
        ReceiptConflictError,
        RunArtifactStore,
        commit_ephemeral_receipt,
    )

    try:
        if run_dir is None:
            committed = commit_ephemeral_receipt(result, tool=tool)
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
        committed = RunArtifactStore(directory).commit_receipt(
            result,
            tool=tool,
            producer=tool,
            step="measurement",
        )
    except ReceiptConflictError as exc:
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

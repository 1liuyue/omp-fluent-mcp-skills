"""Write one immutable JSON receipt per operation into a run directory.

Standard library only, so solve scripts can import it without Fluent or MCP.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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
    """Save a measurement before returning its run-relative locator."""
    if run_dir is None:
        return result
    directory = Path(run_dir).resolve()
    try:
        if not (directory / "run.json").is_file():
            raise ValueError("receipt_run_dir must name a run directory containing run.json")
        path = write_receipt(directory, tool, result)
    except (OSError, ValueError) as exc:
        return {"status": "error", "error_code": "receipt_write_failed", "message": str(exc)}
    return {**result, "receipt": path.relative_to(directory).as_posix()}

"""Workbench status adapter — launch, probe, exit, and verify cleanup."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ._adapter_base import (
    WORKBENCH_INTERPRETER_ENV,
    _child_error,
    _cleanup_error,
    _validate_out_dir,
    resolve_interpreter,
    run_child_module_file,
)

_WORKBENCH_TIMEOUT = 900.0
_WORKBENCH_RUNNER_FILE = Path(__file__).resolve().parent / "_workers" / "workbench_runner.py"


async def workbench_status_tool(
    backend: Any,
    *,
    out_dir: str | None = None,
) -> dict[str, Any]:
    """Launch an owned headless Workbench server, read version facts, exit."""
    del backend
    interpreter_path, error = resolve_interpreter(WORKBENCH_INTERPRETER_ENV)
    if error is not None:
        return error

    resolved_out, error = _validate_out_dir(out_dir)
    if error is not None:
        return error

    params = {
        "version": "242",
        "out_dir": str(resolved_out) if resolved_out else None,
    }
    payload, error, interpreter = await asyncio.to_thread(
        run_child_module_file,
        interpreter_env=WORKBENCH_INTERPRETER_ENV,
        worker_file=_WORKBENCH_RUNNER_FILE,
        params=params,
        timeout=_WORKBENCH_TIMEOUT,
        interpreter=interpreter_path,
    )
    if error is not None:
        return error
    assert payload is not None
    if payload.get("error"):
        return _child_error(payload, interpreter)

    cleanup = payload.get("cleanup") or {}
    if cleanup.get("ok") is not True:
        return _cleanup_error("workbench_status", cleanup, interpreter, payload)

    result: dict[str, Any] = {
        "status": "ok",
        "tool": "workbench_status",
        "provenance": (
            "host-side child process; the tool launched and exited its own "
            "headless Workbench server (no project was created or modified)"
        ),
        "interpreter": interpreter,
        "packages": payload.get("packages"),
        "requested_version": payload.get("requested_version"),
        "show_gui": payload.get("show_gui"),
        "launched": payload.get("launched"),
        "server_version_property": payload.get("server_version_property"),
        "framework_version": (payload.get("state") or {}).get("framework_version"),
        "state": payload.get("state"),
        "endpoint": payload.get("endpoint"),
        "workdir_mode": payload.get("workdir_mode"),
        "workdirs": payload.get("workdirs"),
        "temp_workspace_removed": payload.get("temp_workspace_removed"),
        "cleanup": {
            **cleanup,
            "child_returncode": payload.get("_child_returncode"),
        },
        "warnings": payload.get("warnings", []),
        "wrote_files": bool(payload.get("wrote_files")),
    }
    if payload.get("report_path"):
        result["report_path"] = payload["report_path"]
    return result

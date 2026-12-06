"""Offline saved-case inspection via a dedicated FileSession worker."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
from typing import Any

from ._adapter_base import _child_error, run_child_module_file

_FILE_INTERPRETER_ENV = "OMP_PYFLUENT_FILE_PYTHON"
_FILE_TIMEOUT = 300.0
_FILE_RUNNER = Path(__file__).resolve().parent / "_workers" / "file_session_runner.py"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def inspect_saved_case_tool(
    backend: Any,
    *,
    case_file: str,
    data_file: str | None = None,
    fields: list[str] | None = None,
    surfaces: list[str] | None = None,
    sample_limit: int = 4,
) -> dict[str, Any]:
    """Inspect a saved case/data pair with FileSession without Fluent or a license."""
    del backend
    case_path = Path(case_file).expanduser()
    if not case_path.is_file():
        return {
            "status": "error",
            "error_code": "input_missing",
            "message": f"case file does not exist: {case_path}",
            "argument": "case_file",
        }
    data_path = Path(data_file).expanduser() if data_file else None
    if data_path is not None and not data_path.is_file():
        return {
            "status": "error",
            "error_code": "input_missing",
            "message": f"data file does not exist: {data_path}",
            "argument": "data_file",
        }
    if not fields and data_path is None:
        # Metadata-only inspection is still valid; field reads will be refused.
        pass
    case_sha = _sha256(case_path)
    data_sha = _sha256(data_path) if data_path is not None else None
    params = {
        "case_file": str(case_path.resolve()),
        "data_file": str(data_path.resolve()) if data_path is not None else None,
        "fields": list(fields) if fields else None,
        "surfaces": list(surfaces) if surfaces else None,
        "sample_limit": max(1, min(int(sample_limit), 64)),
    }
    payload, error, interpreter = run_child_module_file(
        interpreter_env=_FILE_INTERPRETER_ENV,
        worker_file=_FILE_RUNNER,
        params=params,
        timeout=_FILE_TIMEOUT,
        interpreter_default=sys.executable,
    )
    if error is not None:
        return error
    assert payload is not None
    if payload.get("error"):
        return _child_error(payload, interpreter)
    if _sha256(case_path) != case_sha:
        return {
            "status": "error",
            "error_code": "input_modified",
            "message": "case file changed during the inspection",
            "case_sha256_before": case_sha,
        }
    if data_path is not None and _sha256(data_path) != data_sha:
        return {
            "status": "error",
            "error_code": "input_modified",
            "message": "data file changed during the inspection",
            "data_sha256_before": data_sha,
        }
    return {
        **payload,
        "interpreter": interpreter,
        "inputs_unchanged": True,
        "case_sha256": case_sha,
        "data_sha256": data_sha,
    }


__all__ = ["inspect_saved_case_tool"]

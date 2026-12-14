"""Persistent stdio JSON-lines worker host for heavy offline runners.

Loads a target worker module (e.g. ``viz_runner.py``, ``plot_runner.py``,
``dpf_runner.py``) once so expensive imports (PyVista/VTK, Matplotlib, DPF)
stay warm across MCP tool calls. Each stdin line is a JSON object
``{"id": "...", "params": {...}}`` and each stdout line is a single JSON
response prefixed with ``OMP_WARM_RESULT:``.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import traceback
from pathlib import Path
from typing import Any, Callable

WARM_MARKER = "OMP_WARM_RESULT:"


def _load_worker_job(worker_file: Path) -> Callable[[dict[str, Any]], dict[str, Any]]:
    worker_dir = str(worker_file.parent)
    if worker_dir not in sys.path:
        sys.path.insert(0, worker_dir)
    spec = importlib.util.spec_from_file_location("omp_warm_worker_mod", worker_file)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load worker module from {worker_file}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for name in dir(module):
        if name.startswith("run_") and name.endswith("_job"):
            fn = getattr(module, name)
            if callable(fn):
                return fn
    raise RuntimeError(f"worker {worker_file.name} does not expose a run_*_job(params) function")


def main() -> int:
    if len(sys.argv) < 2:
        sys.stderr.write("usage: persistent_loop.py <worker_file>\n")
        return 2
    worker_file = Path(sys.argv[1]).resolve()
    try:
        job_fn = _load_worker_job(worker_file)
    except Exception:  # noqa: BLE001
        sys.stderr.write(traceback.format_exc())
        return 1

    # Signal ready so the parent knows module import succeeded.
    sys.stdout.write(f"{WARM_MARKER}{json.dumps({'ready': True, 'worker': worker_file.name})}\n")
    sys.stdout.flush()

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        req_id: str | None = None
        try:
            req = json.loads(line)
            if req.get("cmd") == "shutdown":
                break
            req_id = req.get("id")
            params = req.get("params") or {}
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                payload = job_fn(params)
            if not isinstance(payload, dict):
                payload = {
                    "ok": False,
                    "error_code": "script_failed",
                    "error_class": "internal",
                    "recovery": {"kind": "retry", "retryable": True},
                    "message": "worker returned non-dict",
                }
            resp = {
                "id": req_id,
                "ok": True,
                "payload": payload,
                "captured_stdout": buf.getvalue()[-2000:],
            }
        except Exception as exc:  # noqa: BLE001
            resp = {
                "id": req_id,
                "ok": False,
                "error_code": "script_failed",
                "error_class": "internal",
                "recovery": {"kind": "retry", "retryable": True},
                "message": f"{type(exc).__name__}: {exc}",
                "traceback": traceback.format_exc()[-2000:],
            }
        sys.stdout.write(f"{WARM_MARKER}{json.dumps(resp, default=str)}\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

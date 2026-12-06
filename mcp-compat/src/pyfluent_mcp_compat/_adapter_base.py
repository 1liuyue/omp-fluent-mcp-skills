"""Shared child-process contract for peripheral adapters.

Every peripheral tool follows the same bounded contract:
* the child script is passed on stdin (``python -``) from the OS temp directory;
* the child prints exactly one JSON object behind :data:`RESULT_MARKER`;
* every failure is returned as a structured ``{"status": "error", ...}`` dict.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

RESULT_MARKER = "@@OMP_MCP_RESULT@@"

DPF_INTERPRETER_ENV = "OMP_PYFLUENT_DPF_PYTHON"
WORKBENCH_INTERPRETER_ENV = "OMP_PYFLUENT_WORKBENCH_PYTHON"
PLOT_INTERPRETER_ENV = "OMP_PYFLUENT_PLOT_PYTHON"
VIZ_INTERPRETER_ENV = "OMP_PYFLUENT_VIZ_PYTHON"
VIZ_WORKER_ENV = "OMP_FLUENT_VIZ_WORKER"

_STDERR_TAIL_CHARS = 4000


@dataclass(frozen=True)
class ScriptRun:
    """Outcome of one child-process execution."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


def run_script(
    argv: list[str],
    script: str,
    *,
    timeout: float,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
) -> ScriptRun:
    """Execute ``argv`` feeding ``script`` on stdin.

    This is the only place that touches :mod:`subprocess`; unit tests patch it
    to avoid starting real DPF/Workbench servers.
    """
    try:
        completed = subprocess.run(
            argv,
            input=script,
            capture_output=True,
            text=True,
            timeout=timeout,
            cwd=cwd,
            env=env,
            encoding="utf-8",
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        return ScriptRun(
            returncode=-1,
            stdout=_as_text(exc.stdout),
            stderr=_as_text(exc.stderr),
            timed_out=True,
        )
    except OSError as exc:
        # The interpreter path exists but cannot be executed (wrong binary,
        # permission problem, ...). Report it like any other child failure.
        return ScriptRun(
            returncode=-2,
            stdout="",
            stderr=f"{type(exc).__name__}: {exc}",
        )
    return ScriptRun(
        returncode=completed.returncode,
        stdout=completed.stdout or "",
        stderr=completed.stderr or "",
    )


_DEFAULT_RUN_SCRIPT = run_script


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return str(value)


def _tail(text: str, limit: int = _STDERR_TAIL_CHARS) -> str:
    text = (text or "").strip()
    return text[-limit:] if len(text) > limit else text


def resolve_interpreter(
    env_var: str,
    *,
    default: str | None = None,
) -> tuple[Path | None, dict[str, Any] | None]:
    """Resolve the interpreter named by ``env_var`` (falling back to ``default``)."""
    raw = os.environ.get(env_var, "").strip().strip('"')
    source = env_var
    if not raw and default:
        raw = default
        source = f"{env_var} (default sys.executable)"
    if not raw:
        return None, {
            "status": "error",
            "error_code": "environment_not_configured",
            "message": (
                f"{env_var} is not set; point it at the dedicated interpreter "
                "that owns this optional library."
            ),
            "environment_variables": [env_var],
        }
    path = Path(raw).expanduser()
    if not path.is_file():
        return None, {
            "status": "error",
            "error_code": "interpreter_missing",
            "message": f"{source} does not point at an existing interpreter: {path}",
            "interpreter": str(path),
            "environment_variables": [env_var],
        }
    return path, None


def parse_child_result(stdout: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Extract the last marker-tagged JSON object the child printed."""
    raw: str | None = None
    for line in stdout.splitlines():
        index = line.rfind(RESULT_MARKER)
        if index >= 0:
            raw = line[index + len(RESULT_MARKER) :].strip()
    if raw is None:
        return None, {
            "status": "error",
            "error_code": "result_parse_failed",
            "message": "child script did not emit the OMP result marker",
            "stdout_tail": _tail(stdout),
        }
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        return None, {
            "status": "error",
            "error_code": "result_parse_failed",
            "message": f"child result is not valid JSON: {exc}",
            "stdout_tail": _tail(raw),
        }
    if not isinstance(payload, dict):
        return None, {
            "status": "error",
            "error_code": "result_parse_failed",
            "message": f"child result is {type(payload).__name__}, expected a JSON object",
            "stdout_tail": _tail(raw),
        }
    return payload, None


def run_child_script(
    *,
    interpreter_env: str,
    script: str,
    timeout: float,
    extra_env: dict[str, str] | None = None,
    interpreter_default: str | None = None,
    interpreter: Path | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    """Resolve the interpreter, run ``script``, and parse its JSON result."""
    if interpreter is None:
        interpreter, error = resolve_interpreter(
            interpreter_env, default=interpreter_default
        )
        if error is not None:
            return None, error, None
    assert interpreter is not None

    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if extra_env:
        env.update(extra_env)

    run = run_script(
        [str(interpreter), "-"],
        script,
        timeout=timeout,
        cwd=tempfile.gettempdir(),
        env=env,
    )
    if run.timed_out:
        return (
            None,
            {
                "status": "error",
                "error_code": "script_failed",
                "message": f"child script timed out after {timeout:g} s",
                "interpreter": str(interpreter),
                "stderr_tail": _tail(run.stderr),
            },
            str(interpreter),
        )
    if run.returncode != 0:
        return (
            None,
            {
                "status": "error",
                "error_code": "script_failed",
                "message": f"child script exited with return code {run.returncode}",
                "interpreter": str(interpreter),
                "returncode": run.returncode,
                "stderr_tail": _tail(run.stderr),
                "stdout_tail": _tail(run.stdout),
            },
            str(interpreter),
        )
    payload, error = parse_child_result(run.stdout)
    if error is not None:
        error["interpreter"] = str(interpreter)
        error["stderr_tail"] = _tail(run.stderr)
        return None, error, str(interpreter)
    assert payload is not None
    payload["_child_returncode"] = run.returncode
    payload["_child_stderr_tail"] = _tail(run.stderr)
    return payload, None, str(interpreter)


def run_child_module_file(
    *,
    interpreter_env: str,
    worker_file: Path,
    params: dict[str, Any],
    timeout: float,
    extra_env: dict[str, str] | None = None,
    interpreter_default: str | None = None,
    interpreter: Path | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, str | None]:
    """Execute a real Python worker file feeding JSON ``params`` on stdin."""
    if interpreter is None:
        interpreter, error = resolve_interpreter(
            interpreter_env, default=interpreter_default
        )
        if error is not None:
            return None, error, None
    assert interpreter is not None

    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    if extra_env:
        env.update(extra_env)

    # Try persistent warm worker pool when run_script is unpatched (real execution).
    if run_script is _DEFAULT_RUN_SCRIPT and not extra_env:
        from ._worker_pool import get_worker_pool

        warm_payload, used_warm = get_worker_pool().call(
            interpreter=interpreter,
            worker_file=worker_file,
            params=params,
            timeout=timeout,
            env=env,
        )
        if used_warm and warm_payload is not None:
            warm_payload["_child_returncode"] = 0
            warm_payload["_child_stderr_tail"] = ""
            return warm_payload, None, str(interpreter)

    run = run_script(
        [str(interpreter), str(worker_file)],
        json.dumps(params, default=str),
        timeout=timeout,
        cwd=tempfile.gettempdir(),
        env=env,
    )
    if run.timed_out:
        return (
            None,
            {
                "status": "error",
                "error_code": "script_failed",
                "message": f"child worker timed out after {timeout:g} s",
                "interpreter": str(interpreter),
                "stderr_tail": _tail(run.stderr),
            },
            str(interpreter),
        )
    if run.returncode != 0:
        return (
            None,
            {
                "status": "error",
                "error_code": "script_failed",
                "message": f"child worker exited with return code {run.returncode}",
                "interpreter": str(interpreter),
                "returncode": run.returncode,
                "stderr_tail": _tail(run.stderr),
                "stdout_tail": _tail(run.stdout),
            },
            str(interpreter),
        )
    payload, error = parse_child_result(run.stdout)
    if error is not None:
        error["interpreter"] = str(interpreter)
        error["stderr_tail"] = _tail(run.stderr)
        return None, error, str(interpreter)
    assert payload is not None
    payload["_child_returncode"] = run.returncode
    payload["_child_stderr_tail"] = _tail(run.stderr)
    return payload, None, str(interpreter)


def _child_error(payload: dict[str, Any], interpreter: str | None) -> dict[str, Any]:
    """Turn a self-reported child error into a structured tool error."""
    child = payload.get("error") or {}
    code = str(child.get("code") or "script_failed")
    result: dict[str, Any] = {
        "status": "error",
        "error_code": code,
        "message": child.get("message") or "child script reported an error",
        "interpreter": interpreter,
    }
    details = {k: v for k, v in child.items() if k not in ("code", "message")}
    if details:
        result["details"] = details
    if payload.get("_child_stderr_tail"):
        result["stderr_tail"] = payload["_child_stderr_tail"]
    return result


def _cleanup_error(
    tool: str,
    cleanup: dict[str, Any],
    interpreter: str | None,
    payload: dict[str, Any],
) -> dict[str, Any]:
    return {
        "status": "error",
        "error_code": "cleanup_failed",
        "message": f"{tool}: the child reported an unverified server cleanup",
        "interpreter": interpreter,
        "cleanup": cleanup,
        "child_execution": {
            "returncode": payload.get("_child_returncode"),
            "stderr_tail": payload.get("_child_stderr_tail"),
        },
    }


def _validate_out_dir(out_dir: str | None) -> tuple[Path | None, dict[str, Any] | None]:
    """Create ``out_dir`` only when the caller supplied one."""
    if out_dir is None:
        return None, None
    raw = out_dir.strip()
    if not raw:
        return None, {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "out_dir was empty; omit it or pass a writable directory",
            "argument": "out_dir",
        }
    path = Path(raw).expanduser()
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return None, {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"cannot create out_dir {path}: {exc}",
            "argument": "out_dir",
        }
    return path.resolve(), None


def _render(script: str, params: dict[str, Any]) -> str:
    """Substitute the parameter block into a child script template."""
    return script.replace("__PARAMS__", repr(params))


def _cff_stem(path: Path) -> str | None:
    """Return the .cas.h5/.dat.h5 stem without its suffix, or None."""
    name = path.name
    for suffix in (".cas.h5", ".dat.h5"):
        if name.lower().endswith(suffix):
            return name[: -len(suffix)]
    return None


def viz_worker_path() -> Path | None:
    """Return the configured project worker, or the repository default."""
    raw = os.environ.get(VIZ_WORKER_ENV)
    if raw:
        candidate = Path(raw).expanduser()
        return candidate if candidate.is_file() else None
    fallback = Path(__file__).resolve().parents[3] / "scripts" / "fluent_viz_worker.py"
    return fallback if fallback.is_file() else None

"""Isolated batch subprocess execution with file-based JSON IPC and Windows Job Object cleanup.

Replaces persistent WarmWorkerPool:
- Each batch job runs in a fresh subprocess with sanitized minimal env and ``shell=False``.
- On Windows, child processes are attached to a Job Object with ``KILL_ON_JOB_CLOSE`` so
  timeouts cleanly reap the entire process tree.
- Once started, a timed-out or non-zero job NEVER silently retries in-place.
"""
from __future__ import annotations

import ctypes
import json
import os
import secrets
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from ..security import build_minimal_env


class JobExecutionError(RuntimeError):
    """Raised when a batch job fails or times out."""

    def __init__(self, code: str, message: str, *, job_id: str) -> None:
        super().__init__(message)
        self.code = code
        self.job_id = job_id


@dataclass(frozen=True)
class AsyncJobRecord:
    job_id: str
    status: str  # "completed" | "failed" | "timeout"
    returncode: int | None
    elapsed_s: float
    job_file: str
    result_file: str
    result: dict[str, Any] | None
    stderr_tail: str


_PROCESS_TERMINATE = 0x0001
_PROCESS_SET_QUOTA = 0x0100
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000


def _configure_kernel32_job_api(kernel32: Any) -> None:
    """Configure 64-bit-safe argtypes/restype for Win32 Job Object APIs."""
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.SetInformationJobObject.restype = ctypes.c_int
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.AssignProcessToJobObject.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.CloseHandle.restype = ctypes.c_int


def _attach_windows_job_object(pid: int) -> int | None:
    if sys.platform != "win32":
        return None
    kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
    _configure_kernel32_job_api(kernel32)
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount", "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class _BASIC_LIMIT(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _EXT_LIMIT(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BASIC_LIMIT),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    info = _EXT_LIMIT()
    info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
        kernel32.CloseHandle(job)
        return None
    proc_handle = kernel32.OpenProcess(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
    if not proc_handle:
        kernel32.CloseHandle(job)
        return None
    try:
        assigned = kernel32.AssignProcessToJobObject(job, proc_handle)
    finally:
        kernel32.CloseHandle(proc_handle)
    if not assigned:
        kernel32.CloseHandle(job)
        return None
    return int(job)


def _close_windows_job_object(job_handle: int | None) -> None:
    if sys.platform == "win32" and job_handle:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle(ctypes.c_void_p(job_handle))


class BatchSubprocessRunner:
    """Runs one batch job in an isolated subprocess via ``job.json`` / ``result.json``."""

    def __init__(self, *, allowed_executables: Sequence[str | Path] | None = None) -> None:
        self._allowed = (
            {str(Path(exe).resolve()).lower() for exe in allowed_executables}
            if allowed_executables is not None
            else None
        )

    @staticmethod
    def run_worker(run_dir: Path, timeout_s: float) -> int:
        """Bound an owned module invocation without buffering Fluent output or exposing connection details."""
        cmd = [sys.executable, '-m', 'omp_fluent_mcp.worker', str(run_dir)]
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, start_new_session=sys.platform != 'win32')
        handle = _attach_windows_job_object(proc.pid)
        try:
            return proc.wait(timeout=timeout_s)
        finally:
            if proc.poll() is None:
                if sys.platform != 'win32':
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                else:
                    proc.kill()
                proc.wait()
            _close_windows_job_object(handle)

    def run_batch(
        self,
        *,
        executable: str | Path,
        script_path: str | Path,
        payload: dict[str, Any],
        work_dir: str | Path,
        timeout_s: float = 120.0,
        extra_env: Mapping[str, str] | None = None,
        extra_args: Sequence[str] = (),
    ) -> AsyncJobRecord:
        exe_resolved = str(Path(executable).resolve())
        if self._allowed is not None and exe_resolved.lower() not in self._allowed:
            raise JobExecutionError(
                "executable_not_allowed",
                f"Executable not in allowlist: {exe_resolved}",
                job_id="rejected",
            )

        script_resolved = Path(script_path).resolve()
        if not script_resolved.is_file():
            raise JobExecutionError(
                "script_not_found",
                f"Batch script does not exist: {script_resolved}",
                job_id="rejected",
            )

        job_id = f"job-{secrets.token_hex(4)}"
        wdir = Path(work_dir).resolve()
        wdir.mkdir(parents=True, exist_ok=True)
        job_file = wdir / f"{job_id}.job.json"
        result_file = wdir / f"{job_id}.result.json"
        job_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        cmd = [exe_resolved, str(script_resolved), "--job", str(job_file), "--out", str(result_file), *extra_args]
        env = build_minimal_env(extra=extra_env)

        started = time.perf_counter()
        proc = subprocess.Popen(
            cmd,
            cwd=wdir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            shell=False,
            start_new_session=(sys.platform != "win32"),
        )
        job_handle = _attach_windows_job_object(proc.pid)
        try:
            _stdout, stderr = proc.communicate(timeout=timeout_s)
            elapsed = round(time.perf_counter() - started, 3)
            if proc.returncode != 0:
                return AsyncJobRecord(
                    job_id=job_id,
                    status="failed",
                    returncode=proc.returncode,
                    elapsed_s=elapsed,
                    job_file=str(job_file),
                    result_file=str(result_file),
                    result=None,
                    stderr_tail=(stderr or "")[-2000:],
                )
            parsed: dict[str, Any] | None = None
            if result_file.is_file():
                try:
                    raw_parsed = json.loads(result_file.read_text(encoding="utf-8"))
                except json.JSONDecodeError as exc:
                    return AsyncJobRecord(
                        job_id=job_id,
                        status="failed",
                        returncode=0,
                        elapsed_s=elapsed,
                        job_file=str(job_file),
                        result_file=str(result_file),
                        result=None,
                        stderr_tail=f"invalid_result_json: {exc}",
                    )
                if not isinstance(raw_parsed, dict):
                    return AsyncJobRecord(
                        job_id=job_id,
                        status="failed",
                        returncode=0,
                        elapsed_s=elapsed,
                        job_file=str(job_file),
                        result_file=str(result_file),
                        result=None,
                        stderr_tail="invalid_result_json: expected JSON object",
                    )
                parsed = raw_parsed
            return AsyncJobRecord(
                job_id=job_id,
                status="completed",
                returncode=0,
                elapsed_s=elapsed,
                job_file=str(job_file),
                result_file=str(result_file),
                result=parsed,
                stderr_tail=(stderr or "")[-2000:],
            )
        except subprocess.TimeoutExpired:
            if sys.platform != "win32":
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            proc.kill()
            _stdout, stderr = proc.communicate()
            elapsed = round(time.perf_counter() - started, 3)
            return AsyncJobRecord(
                job_id=job_id,
                status="timeout",
                returncode=proc.returncode,
                elapsed_s=elapsed,
                job_file=str(job_file),
                result_file=str(result_file),
                result=None,
                stderr_tail=(stderr or "")[-2000:],
            )
        finally:
            _close_windows_job_object(job_handle)

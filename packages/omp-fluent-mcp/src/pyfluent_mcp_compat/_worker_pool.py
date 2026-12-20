"""Persistent warm worker pool for heavy offline adapters (viz, plot, DPF).

Eliminates repeated cold Python + PyVista/VTK/Matplotlib/DPF startup overhead
across consecutive MCP calls while keeping strict process isolation, single
flight per pool key, busy-worker protection, idle eviction, crash fallback and
clean ``atexit`` shutdown.

Each pool key carries ``STARTING`` / ``IDLE`` / ``BUSY`` / ``DEAD`` state and a
non-sensitive runtime fingerprint so concurrent cold starts share one spawn and
an in-flight request can never be evicted out from under its caller.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import os
import subprocess
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_PERSISTENT_LOOP = Path(__file__).resolve().parent / "_workers" / "persistent_loop.py"
_WARM_MARKER = "OMP_WARM_RESULT:"
_DEFAULT_IDLE_SECONDS = 600.0
_WARM_ELIGIBLE_WORKERS = frozenset({"viz_runner.py", "plot_runner.py", "dpf_runner.py"})
_RELEVANT_ENV_PREFIXES = ("OMP_",)
_RELEVANT_ENV_KEYS = frozenset(
    {
        "PYTHONPATH",
        "PYTHONHOME",
        "PYTHONUTF8",
        "PYTHONIOENCODING",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
    }
)


def warm_workers_enabled() -> bool:
    raw = os.environ.get("OMP_PYFLUENT_WARM_WORKERS", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def worker_idle_timeout() -> float:
    try:
        return max(30.0, float(os.environ.get("OMP_PYFLUENT_WORKER_IDLE_S", _DEFAULT_IDLE_SECONDS)))
    except ValueError:
        return _DEFAULT_IDLE_SECONDS


def runtime_fingerprint(
    interpreter: Path | str, worker_file: Path | str, env: dict[str, str] | None
) -> str:
    """Hash only non-sensitive configuration that changes worker behavior."""
    relevant = {
        key: str(value)
        for key, value in sorted((env or {}).items())
        if key in _RELEVANT_ENV_KEYS or key.startswith(_RELEVANT_ENV_PREFIXES)
    }
    worker_meta: list[int] | None = None
    try:
        stat = Path(worker_file).stat()
        worker_meta = [stat.st_size, stat.st_mtime_ns]
    except OSError:
        worker_meta = None
    payload = json.dumps(
        {
            "interpreter": str(interpreter),
            "worker": str(worker_file),
            "worker_stat": worker_meta,
            "env": relevant,
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _close_proc(proc: subprocess.Popen[str] | None, *, graceful: bool = True) -> None:
    """Bounded subprocess termination that never blocks indefinitely on a stuck stdin pipe."""
    if proc is None:
        return
    try:
        if proc.poll() is None:
            if graceful and proc.stdin is not None:
                stdin = proc.stdin

                def _send_shutdown() -> None:
                    try:
                        stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                        stdin.flush()
                        stdin.close()
                    except OSError:
                        pass

                sender = threading.Thread(target=_send_shutdown, daemon=True)
                sender.start()
                sender.join(timeout=1.0)
                if not sender.is_alive():
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        pass
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass


@dataclass
class _WarmWorkerProcess:
    key: tuple[str, str, str]
    proc: subprocess.Popen[str] | None = None
    state: str = "STARTING"
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_used: float = field(default_factory=time.monotonic)
    calls_served: int = 0

    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def close(self) -> None:
        _close_proc(self.proc, graceful=True)


class WarmWorkerPool:
    """Thread-safe pool of persistent stdio JSON-lines worker processes."""

    def __init__(self, max_workers: int = 8) -> None:
        self._guard = threading.RLock()
        self._cond = threading.Condition(self._guard)
        self._workers: dict[tuple[str, str, str], _WarmWorkerProcess] = {}
        self._max_workers = max(1, int(max_workers))

    def _evict_idle_locked(self) -> None:
        """Close DEAD workers and IDLE workers past their TTL. Never touches BUSY/STARTING."""
        now = time.monotonic()
        ttl = worker_idle_timeout()
        stale = [
            key
            for key, worker in self._workers.items()
            if worker.state == "DEAD"
            or (
                worker.state == "IDLE"
                and (not worker.is_alive() or now - worker.last_used > ttl)
            )
        ]
        for key in stale:
            worker = self._workers.pop(key, None)
            if worker is not None:
                worker.state = "DEAD"
                worker.close()

    def _evict_oldest_idle_locked(self) -> bool:
        idle = [
            (worker.last_used, key, worker)
            for key, worker in self._workers.items()
            if worker.state == "IDLE"
        ]
        if not idle:
            return False
        _, key, worker = min(idle, key=lambda item: item[0])
        self._workers.pop(key, None)
        worker.state = "DEAD"
        worker.close()
        return True

    def _spawn_worker(
        self,
        interpreter: Path,
        worker_file: Path,
        env: dict[str, str],
        startup_timeout: float = 45.0,
    ) -> _WarmWorkerProcess | None:
        proc = subprocess.Popen(
            [str(interpreter), str(_PERSISTENT_LOOP), str(worker_file)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=tempfile.gettempdir(),
            env=env,
        )
        ready_line: list[str] = []

        def _read_ready() -> None:
            assert proc.stdout is not None
            for line in proc.stdout:
                if line.startswith(_WARM_MARKER):
                    ready_line.append(line[len(_WARM_MARKER) :].strip())
                    return

        reader = threading.Thread(target=_read_ready, daemon=True)
        reader.start()
        reader.join(timeout=startup_timeout)
        if not ready_line:
            _close_proc(proc, graceful=False)
            return None
        try:
            banner = json.loads(ready_line[0])
            if not banner.get("ready"):
                _close_proc(proc, graceful=False)
                return None
        except ValueError:
            _close_proc(proc, graceful=False)
            return None
        return _WarmWorkerProcess(
            key=(str(interpreter), str(worker_file), ""), proc=proc, state="IDLE"
        )

    def _lease_worker(
        self,
        interpreter: Path,
        worker_file: Path,
        env: dict[str, str],
        *,
        timeout: float,
    ) -> _WarmWorkerProcess | None:
        """Acquire an IDLE worker or single-flight a cold spawn within ``timeout``."""
        key = (
            str(interpreter),
            str(worker_file),
            runtime_fingerprint(interpreter, worker_file, env),
        )
        deadline = time.monotonic() + max(0.0, timeout)
        waited_start: _WarmWorkerProcess | None = None
        with self._cond:
            while True:
                if waited_start is not None:
                    if waited_start.state == "FAILED":
                        return None
                    waited_start = None
                self._evict_idle_locked()
                existing = self._workers.get(key)
                if existing is None:
                    if len(self._workers) >= self._max_workers:
                        if self._evict_oldest_idle_locked():
                            continue
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            return None
                        self._cond.wait(timeout=remaining)
                        continue
                    slot = _WarmWorkerProcess(key=key, proc=None, state="STARTING")
                    self._workers[key] = slot
                    break
                if existing.state == "IDLE":
                    if not existing.is_alive():
                        self._workers.pop(key, None)
                        existing.state = "DEAD"
                        existing.close()
                        continue
                    existing.state = "BUSY"
                    existing.last_used = time.monotonic()
                    return existing
                if existing.state == "DEAD":
                    self._workers.pop(key, None)
                    existing.close()
                    continue
                # STARTING or BUSY: wait for the owner to publish state.
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                if existing.state == "STARTING":
                    waited_start = existing
                self._cond.wait(timeout=remaining)

        remaining = deadline - time.monotonic()
        spawned: _WarmWorkerProcess | None = None
        if remaining > 0:
            try:
                spawned = self._spawn_worker(
                    interpreter, worker_file, env, startup_timeout=min(45.0, remaining)
                )
            except Exception:  # noqa: BLE001 - spawn failure is shared with waiters
                spawned = None
        with self._cond:
            current = self._workers.get(key)
            if current is not slot:
                if spawned is not None:
                    spawned.close()
                self._cond.notify_all()
                return None
            if spawned is None:
                self._workers.pop(key, None)
                slot.state = "FAILED"
                self._cond.notify_all()
                return None
            slot.state = "REPLACED"
            spawned.key = key
            spawned.last_used = time.monotonic()
            if deadline - time.monotonic() <= 0:
                spawned.state = "IDLE"
                self._workers[key] = spawned
                self._cond.notify_all()
                return None
            spawned.state = "BUSY"
            self._workers[key] = spawned
            self._cond.notify_all()
            return spawned

    def _release_worker(self, worker: _WarmWorkerProcess, *, healthy: bool) -> None:
        should_close = False
        with self._cond:
            current = self._workers.get(worker.key)
            if current is worker:
                if healthy and worker.is_alive():
                    worker.state = "IDLE"
                    worker.last_used = time.monotonic()
                else:
                    self._workers.pop(worker.key, None)
                    worker.state = "DEAD"
                    should_close = True
            elif not healthy:
                worker.state = "DEAD"
                should_close = True
            self._cond.notify_all()
        if should_close:
            worker.close()

    def _drop_worker(self, worker: _WarmWorkerProcess) -> None:
        with self._cond:
            if self._workers.get(worker.key) is worker:
                self._workers.pop(worker.key, None)
            worker.state = "DEAD"
            self._cond.notify_all()
        worker.close()

    def call(
        self,
        *,
        interpreter: Path,
        worker_file: Path,
        params: dict[str, Any],
        timeout: float,
        env: dict[str, str],
    ) -> tuple[dict[str, Any] | None, bool]:
        """Invoke a warm worker. Returns ``(payload, used_warm_pool)``."""
        payload, used, _dispatched, _err = self.call_with_status(
            interpreter=interpreter,
            worker_file=worker_file,
            params=params,
            timeout=timeout,
            env=env,
        )
        return payload, used

    def call_with_status(
        self,
        *,
        interpreter: Path,
        worker_file: Path,
        params: dict[str, Any],
        timeout: float,
        env: dict[str, str],
    ) -> tuple[dict[str, Any] | None, bool, bool, str | None]:
        """Invoke a warm worker and distinguish pre-dispatch miss from in-flight failure.

        Returns ``(payload, used_warm_pool, dispatched, error_message)``.
        Callers must NOT fall back to one-shot execution when ``dispatched=True``.
        """
        if not warm_workers_enabled() or worker_file.name not in _WARM_ELIGIBLE_WORKERS:
            return None, False, False, None
        deadline = time.monotonic() + max(0.0, timeout)
        worker = self._lease_worker(interpreter, worker_file, env, timeout=timeout)
        if worker is None:
            return None, False, False, None

        req_id = uuid.uuid4().hex
        req_line = json.dumps({"id": req_id, "params": params}, default=str) + "\n"
        dropped = False
        healthy = False
        dispatched = False
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                healthy = True
                return None, False, False, None
            with worker.lock:
                if (
                    not worker.is_alive()
                    or worker.proc is None
                    or worker.proc.stdin is None
                    or worker.proc.stdout is None
                ):
                    self._drop_worker(worker)
                    dropped = True
                    return None, False, False, None
                try:
                    worker.proc.stdin.write(req_line)
                    worker.proc.stdin.flush()
                    dispatched = True
                except OSError:
                    self._drop_worker(worker)
                    dropped = True
                    return None, False, False, None

                result_holder: list[str] = []

                def _read_resp() -> None:
                    assert worker.proc is not None and worker.proc.stdout is not None
                    for line in worker.proc.stdout:
                        if line.startswith(_WARM_MARKER):
                            result_holder.append(line[len(_WARM_MARKER) :].strip())
                            return

                reader = threading.Thread(target=_read_resp, daemon=True)
                reader.start()
                reader.join(timeout=remaining)
                if not result_holder:
                    self._drop_worker(worker)
                    dropped = True
                    return None, False, True, f"warm worker timed out after {timeout:g} s"

                worker.calls_served += 1
                try:
                    envelope = json.loads(result_holder[0])
                except ValueError:
                    self._drop_worker(worker)
                    dropped = True
                    return None, False, True, "warm worker emitted invalid JSON response"

                if envelope.get("id") != req_id:
                    self._drop_worker(worker)
                    dropped = True
                    return None, False, True, "warm worker response id mismatch"
                healthy = True
                if not envelope.get("ok"):
                    msg = str(envelope.get("message") or "warm worker job failed")
                    return None, False, True, msg
                payload = envelope.get("payload")
                if not isinstance(payload, dict):
                    healthy = False
                    self._drop_worker(worker)
                    dropped = True
                    return None, False, True, "warm worker returned non-dict payload"
                payload = dict(payload)
                payload["_warm_worker"] = True
                payload["_warm_worker_calls"] = worker.calls_served
                return payload, True, True, None
        except Exception as exc:  # noqa: BLE001
            healthy = False
            if not dropped:
                self._drop_worker(worker)
                dropped = True
            return None, False, dispatched, f"{type(exc).__name__}: {exc}"
        finally:
            if not dropped:
                self._release_worker(worker, healthy=healthy)

    def stats(self) -> dict[str, Any]:
        with self._cond:
            self._evict_idle_locked()
            return {
                "enabled": warm_workers_enabled(),
                "max_workers": self._max_workers,
                "active_workers": [
                    {
                        "interpreter": k[0],
                        "worker": Path(k[1]).name,
                        "config_fingerprint": k[2],
                        "pid": w.proc.pid if w.proc is not None else None,
                        "state": w.state,
                        "alive": w.is_alive(),
                        "calls_served": w.calls_served,
                    }
                    for k, w in self._workers.items()
                ],
            }

    def shutdown_all(self) -> None:
        with self._cond:
            workers = list(self._workers.values())
            self._workers.clear()
            for worker in workers:
                worker.state = "DEAD"
            self._cond.notify_all()
        for worker in workers:
            worker.close()


_GLOBAL_POOL = WarmWorkerPool()
atexit.register(_GLOBAL_POOL.shutdown_all)


def get_worker_pool() -> WarmWorkerPool:
    return _GLOBAL_POOL

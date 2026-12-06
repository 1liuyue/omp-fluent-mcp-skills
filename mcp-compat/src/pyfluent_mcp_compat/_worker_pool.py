"""Persistent warm worker pool for heavy offline adapters (viz, plot, DPF).

Eliminates repeated cold Python + PyVista/VTK/Matplotlib/DPF startup overhead
across consecutive MCP calls while keeping strict process isolation, idle
eviction, crash fallback, and clean ``atexit`` shutdown.
"""
from __future__ import annotations

import atexit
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


def warm_workers_enabled() -> bool:
    raw = os.environ.get("OMP_PYFLUENT_WARM_WORKERS", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def worker_idle_timeout() -> float:
    try:
        return max(30.0, float(os.environ.get("OMP_PYFLUENT_WORKER_IDLE_S", _DEFAULT_IDLE_SECONDS)))
    except ValueError:
        return _DEFAULT_IDLE_SECONDS


@dataclass
class _WarmWorkerProcess:
    key: tuple[str, str]
    proc: subprocess.Popen[str]
    lock: threading.Lock = field(default_factory=threading.Lock)
    last_used: float = field(default_factory=time.monotonic)
    calls_served: int = 0

    def is_alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        try:
            if self.is_alive() and self.proc.stdin is not None:
                try:
                    self.proc.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
                    self.proc.stdin.flush()
                    self.proc.stdin.close()
                except OSError:
                    pass
                try:
                    self.proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=2.0)
        finally:
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass


class WarmWorkerPool:
    """Thread-safe pool of persistent stdio JSON-lines worker processes."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._workers: dict[tuple[str, str], _WarmWorkerProcess] = {}

    def _evict_idle_locked(self) -> None:
        now = time.monotonic()
        ttl = worker_idle_timeout()
        stale = [
            key
            for key, worker in self._workers.items()
            if (not worker.is_alive()) or (now - worker.last_used > ttl)
        ]
        for key in stale:
            worker = self._workers.pop(key, None)
            if worker is not None:
                worker.close()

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
        # Wait for ready banner with bounded timeout via helper thread.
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
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
            return None
        try:
            banner = json.loads(ready_line[0])
            if not banner.get("ready"):
                proc.kill()
                return None
        except ValueError:
            proc.kill()
            return None
        return _WarmWorkerProcess(key=(str(interpreter), str(worker_file)), proc=proc)

    def _get_or_start(
        self,
        interpreter: Path,
        worker_file: Path,
        env: dict[str, str],
    ) -> _WarmWorkerProcess | None:
        key = (str(interpreter), str(worker_file))
        with self._guard:
            self._evict_idle_locked()
            existing = self._workers.get(key)
            if existing is not None and existing.is_alive():
                return existing
            if existing is not None:
                self._workers.pop(key, None)
                existing.close()
        spawned = self._spawn_worker(interpreter, worker_file, env)
        if spawned is None:
            return None
        with self._guard:
            self._workers[key] = spawned
        return spawned

    def call(
        self,
        *,
        interpreter: Path,
        worker_file: Path,
        params: dict[str, Any],
        timeout: float,
        env: dict[str, str],
    ) -> tuple[dict[str, Any] | None, bool]:
        """Invoke a warm worker. Returns ``(payload, used_warm_pool)``.

        If the warm worker cannot start, crashes, or times out, returns
        ``(None, False)`` so the caller can fall back cleanly to one-shot execution.
        """
        if not warm_workers_enabled() or worker_file.name not in _WARM_ELIGIBLE_WORKERS:
            return None, False
        worker = self._get_or_start(interpreter, worker_file, env)
        if worker is None:
            return None, False

        req_id = uuid.uuid4().hex
        req_line = json.dumps({"id": req_id, "params": params}, default=str) + "\n"
        with worker.lock:
            if not worker.is_alive() or worker.proc.stdin is None or worker.proc.stdout is None:
                self._drop_worker(worker.key)
                return None, False
            try:
                worker.proc.stdin.write(req_line)
                worker.proc.stdin.flush()
            except OSError:
                self._drop_worker(worker.key)
                return None, False

            result_holder: list[str] = []

            def _read_resp() -> None:
                assert worker.proc.stdout is not None
                for line in worker.proc.stdout:
                    if line.startswith(_WARM_MARKER):
                        result_holder.append(line[len(_WARM_MARKER) :].strip())
                        return

            reader = threading.Thread(target=_read_resp, daemon=True)
            reader.start()
            reader.join(timeout=timeout)
            if not result_holder:
                self._drop_worker(worker.key)
                return None, False

            worker.last_used = time.monotonic()
            worker.calls_served += 1
            try:
                envelope = json.loads(result_holder[0])
            except ValueError:
                self._drop_worker(worker.key)
                return None, False

            if envelope.get("id") != req_id or not envelope.get("ok"):
                return None, False
            payload = envelope.get("payload")
            if not isinstance(payload, dict):
                return None, False
            payload = dict(payload)
            payload["_warm_worker"] = True
            payload["_warm_worker_calls"] = worker.calls_served
            return payload, True

    def _drop_worker(self, key: tuple[str, str]) -> None:
        with self._guard:
            worker = self._workers.pop(key, None)
        if worker is not None:
            worker.close()

    def stats(self) -> dict[str, Any]:
        with self._guard:
            self._evict_idle_locked()
            return {
                "enabled": warm_workers_enabled(),
                "active_workers": [
                    {
                        "interpreter": k[0],
                        "worker": Path(k[1]).name,
                        "pid": w.proc.pid,
                        "alive": w.is_alive(),
                        "calls_served": w.calls_served,
                    }
                    for k, w in self._workers.items()
                ],
            }

    def shutdown_all(self) -> None:
        with self._guard:
            workers = list(self._workers.values())
            self._workers.clear()
        for worker in workers:
            worker.close()


_GLOBAL_POOL = WarmWorkerPool()
atexit.register(_GLOBAL_POOL.shutdown_all)


def get_worker_pool() -> WarmWorkerPool:
    return _GLOBAL_POOL

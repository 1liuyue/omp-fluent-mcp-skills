"""Phase 3 regressions: warm worker pool lifecycle and single-flight behavior."""
from __future__ import annotations

import json
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import pyfluent_mcp_compat._worker_pool as worker_pool


class _Pipe:
    def __init__(self, on_line):
        self._on_line = on_line

    def write(self, text):
        self._on_line(text)

    def flush(self):
        pass

    def close(self):
        pass


class _FakeProc:
    """In-process stand-in for the persistent-loop subprocess."""

    def __init__(self, pid: int, *, delay: float = 0.0, fail_poll: bool = False):
        self.pid = pid
        self.delay = delay
        self.fail_poll = fail_poll
        self._responses: queue.Queue[str | None] = queue.Queue()
        self.stdout = self._stdout()
        self.stdin = _Pipe(self._handle_write)
        self._closed = False

    def _handle_write(self, line: str) -> None:
        req_line, sep, rest = line.partition("\n")
        if not sep:
            return
        req = json.loads(req_line)
        if req.get("cmd") == "shutdown":
            self._responses.put(None)
            return

        def responder():
            if self.delay:
                time.sleep(self.delay)
            payload = {"id": req["id"], "ok": True, "payload": {"echo": req["params"]}}
            self._responses.put("OMP_WARM_RESULT:" + json.dumps(payload))

        threading.Thread(target=responder, daemon=True).start()

    def _stdout(self):
        proc = self

        class _Out:
            def __iter__(self):
                while True:
                    item = proc._responses.get()
                    if item is None:
                        return
                    yield item + "\n"

            def close(self):
                proc._responses.put(None)

        return _Out()

    def poll(self):
        if self.fail_poll:
            return 1
        return 0 if self._closed else None

    def kill(self):
        self._closed = True
        self._responses.put(None)

    def wait(self, timeout=None):
        self._closed = True
        return 0

    stderr = None


def _make_worker(pid: int, key=("py", "viz_runner.py", "fp"), *, delay=0.0, fail_poll=False):
    return worker_pool._WarmWorkerProcess(
        key=key, proc=_FakeProc(pid, delay=delay, fail_poll=fail_poll), state="IDLE"
    )


class WorkerPoolLifecycleTests(unittest.TestCase):
    def _spawn_recorder(self, workers):
        spawns = []
        lock = threading.Lock()

        def fake_spawn(interpreter, worker_file, env, startup_timeout=45.0):
            with lock:
                spawns.append((str(interpreter), str(worker_file), dict(env or {})))
                index = len(spawns)
            if workers is not None:
                worker = workers(index, interpreter, worker_file, env)
                if worker is not None:
                    worker.key = (str(interpreter), str(worker_file), "")
                return worker
            return _make_worker(index)

        return spawns, fake_spawn

    def test_single_flight_concurrent_call_reuses_worker(self) -> None:
        pool = worker_pool.WarmWorkerPool()
        spawns, fake_spawn = self._spawn_recorder(lambda idx, i, w, e: _make_worker(idx))
        pool._spawn_worker = fake_spawn  # type: ignore[method-assign]
        results: list[tuple[dict | None, bool]] = []
        lock = threading.Lock()

        def worker_call(value):
            payload, used = pool.call(
                interpreter=Path("py"),
                worker_file=Path("viz_runner.py"),
                params={"v": value},
                timeout=5.0,
                env={},
            )
            with lock:
                results.append((payload, used))

        threads = [threading.Thread(target=worker_call, args=(i,)) for i in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.addCleanup(pool.shutdown_all)
        self.assertEqual(len(spawns), 1)
        self.assertTrue(all(used for _, used in results), results)
        self.assertEqual(sorted(p["echo"]["v"] for p, _ in results), [0, 1, 2, 3])
        self.assertEqual([p["_warm_worker_calls"] for p, _ in results].count(1), 1)
        self.assertEqual(len(pool._workers), 1)

    def test_single_flight_failure_is_shared_by_waiters(self) -> None:
        pool = worker_pool.WarmWorkerPool()
        gate = threading.Barrier(2, timeout=5)
        spawns = {"n": 0}
        lock = threading.Lock()

        def fake_spawn(interpreter, worker_file, env, startup_timeout=45.0):
            with lock:
                spawns["n"] += 1
            time.sleep(0.1)
            return None

        pool._spawn_worker = fake_spawn  # type: ignore[method-assign]
        results: list[bool] = []

        def lease():
            gate.wait()
            worker = pool._lease_worker(Path("py"), Path("viz_runner.py"), {}, timeout=5.0)
            results.append(worker is not None)

        threads = [threading.Thread(target=lease) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(spawns["n"], 1)
        self.assertEqual(results, [False, False])

    def test_busy_worker_not_evicted_and_idle_ttl_evicts(self) -> None:
        pool = worker_pool.WarmWorkerPool()
        _, fake_spawn = self._spawn_recorder(lambda idx, i, w, e: _make_worker(idx))
        pool._spawn_worker = fake_spawn  # type: ignore[method-assign]
        worker = pool._lease_worker(Path("py"), Path("viz_runner.py"), {}, timeout=5.0)
        self.assertIsNotNone(worker)
        assert worker is not None
        self.assertEqual(worker.state, "BUSY")
        worker.last_used = time.monotonic() - 10_000
        pool._evict_idle_locked()
        self.assertIn(worker.key, pool._workers)
        self.assertIsNone(worker.proc.poll())  # still alive
        pool._release_worker(worker, healthy=True)
        self.assertEqual(worker.state, "IDLE")
        worker.last_used = time.monotonic() - 10_000
        pool._evict_idle_locked()
        self.assertNotIn(worker.key, pool._workers)
        self.assertEqual(worker.proc.poll(), 0)

    def test_crashed_worker_is_rebuilt(self) -> None:
        pool = worker_pool.WarmWorkerPool()
        spawns, fake_spawn = self._spawn_recorder(lambda idx, i, w, e: _make_worker(idx))
        pool._spawn_worker = fake_spawn  # type: ignore[method-assign]
        first = pool._lease_worker(Path("py"), Path("viz_runner.py"), {}, timeout=5.0)
        assert first is not None
        pool._release_worker(first, healthy=True)
        first.proc.fail_poll = True  # simulate crash while idle
        second = pool._lease_worker(Path("py"), Path("viz_runner.py"), {}, timeout=5.0)
        self.addCleanup(pool.shutdown_all)
        self.assertIsNotNone(second)
        assert second is not None
        self.assertIsNot(second, first)
        self.assertEqual(second.proc.pid, 2)
        self.assertEqual(len(spawns), 2)

    def test_timeout_drops_worker_and_releases_capacity(self) -> None:
        pool = worker_pool.WarmWorkerPool(max_workers=1)
        slow_workers = lambda idx, i, w, e: _make_worker(idx, delay=2.0)
        _, fake_spawn = self._spawn_recorder(slow_workers)
        pool._spawn_worker = fake_spawn  # type: ignore[method-assign]
        started = time.monotonic()
        payload, used = pool.call(
            interpreter=Path("py"),
            worker_file=Path("viz_runner.py"),
            params={"v": 1},
            timeout=0.2,
            env={},
        )
        elapsed = time.monotonic() - started
        self.assertFalse(used)
        self.assertIsNone(payload)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(pool._workers, {})
        # capacity was released and a fresh worker can start
        pool._spawn_worker = lambda *a, **k: _make_worker(9)  # type: ignore[method-assign]
        fresh = pool._lease_worker(Path("py"), Path("viz_runner.py"), {}, timeout=1.0)
        self.addCleanup(pool.shutdown_all)
        self.assertIsNotNone(fresh)

    def test_max_workers_cap_and_idle_eviction_for_new_key(self) -> None:
        pool = worker_pool.WarmWorkerPool(max_workers=1)
        _, fake_spawn = self._spawn_recorder(lambda idx, i, w, e: _make_worker(idx))
        pool._spawn_worker = fake_spawn  # type: ignore[method-assign]
        held = pool._lease_worker(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "a"}, timeout=1.0
        )
        assert held is not None
        blocked = pool._lease_worker(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "b"}, timeout=0.05
        )
        self.assertIsNone(blocked)
        pool._release_worker(held, healthy=True)
        admitted = pool._lease_worker(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "b"}, timeout=1.0
        )
        self.addCleanup(pool.shutdown_all)
        self.assertIsNotNone(admitted)
        self.assertIsNot(admitted, held)
        self.assertEqual(pool._workers.get(held.key), None)
        self.assertEqual(len(pool._workers), 1)

    def test_runtime_fingerprint_isolates_relevant_env_only(self) -> None:
        base = worker_pool.runtime_fingerprint(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "a", "UNRELATED": "1"}
        )
        irrelevant_change = worker_pool.runtime_fingerprint(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "a", "UNRELATED": "2"}
        )
        relevant_change = worker_pool.runtime_fingerprint(
            Path("py"), Path("viz_runner.py"), {"OMP_CFG": "b"}
        )
        self.assertEqual(base, irrelevant_change)
        self.assertNotEqual(base, relevant_change)

    def test_adapter_budget_prevents_timeout_retry(self) -> None:
        from unittest import mock

        import pyfluent_mcp_compat._adapter_base as base

        class SlowPool:
            def call(self, **kwargs):
                time.sleep(kwargs["timeout"])
                return None, False

        fallback_calls: list[float] = []

        def spy(cmd, script, timeout, cwd=None, env=None):
            fallback_calls.append(timeout)
            raise AssertionError("fallback must not run after budget exhaustion")

        with mock.patch.object(base, "run_script", spy), mock.patch.object(
            base, "_DEFAULT_RUN_SCRIPT", spy
        ), mock.patch(
            "pyfluent_mcp_compat._worker_pool.get_worker_pool", return_value=SlowPool()
        ):
            payload, error, _ = base.run_child_module_file(
                interpreter_env="OMP_TEST_INTERPRETER",
                worker_file=Path("viz_runner.py"),
                params={"v": 1},
                timeout=0.2,
                interpreter_default=sys.executable,
            )
        self.assertIsNone(payload)
        self.assertIsNotNone(error)
        self.assertIn("timed out", str(error))
        self.assertEqual(fallback_calls, [])

    def test_real_subprocess_worker_reused_and_clean_shutdown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            worker_file = Path(td) / "plot_runner.py"
            worker_file.write_text(
                "def run_plot_job(params):\n"
                "    return {'ok': True, 'echo': params.get('v')}\n",
                encoding="utf-8",
            )
            pool = worker_pool.WarmWorkerPool()
            try:
                p1, used1 = pool.call(
                    interpreter=Path(sys.executable),
                    worker_file=worker_file,
                    params={"v": 1},
                    timeout=30.0,
                    env={"PYTHONUTF8": "1"},
                )
                p2, used2 = pool.call(
                    interpreter=Path(sys.executable),
                    worker_file=worker_file,
                    params={"v": 2},
                    timeout=30.0,
                    env={"PYTHONUTF8": "1"},
                )
                self.assertTrue(used1 and used2)
                self.assertEqual(p1["echo"], 1)
                self.assertEqual(p2["echo"], 2)
                self.assertEqual(p1["_warm_worker_calls"], 1)
                self.assertEqual(p2["_warm_worker_calls"], 2)
                stats = pool.stats()
                self.assertEqual(len(stats["active_workers"]), 1)
                self.assertEqual(stats["active_workers"][0]["state"], "IDLE")
            finally:
                pool.shutdown_all()
            self.assertEqual(pool.stats()["active_workers"], [])


if __name__ == "__main__":
    unittest.main()

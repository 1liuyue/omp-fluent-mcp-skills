"""Regression tests for Phase 1 state-machine & concurrency fixes (SC-01..SC-09)."""
from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from omp_platform.approved_transaction import (
    ApprovedTransaction,
    TransactionBlocked,
    transaction_receipt_id,
)
from omp_platform.checks.init_run import init_run
from omp_platform.evidence_io import RunArtifactStore
from omp_platform.permission_grant import create_grant, revoke_grant
from omp_platform.solver_event_logger import SolverEventLogger
import pyfluent_mcp_compat._adapter_base as adapter_base
from pyfluent_mcp_compat._worker_pool import WarmWorkerPool


class _NoopAdapter:
    mode = "resilient-checkpoint"
    restores_solution = True

    def arm(self, *, transaction_id: str):
        return {"mode": self.mode, "name": transaction_id, "identity": transaction_id, "include_data": True}

    def rollback(self, checkpoint):
        return {"attempted": True, "restored": True, "identity": checkpoint.identity, "mode": checkpoint.mode}


class _DummyNode:
    def __init__(self, value=0.3):
        self.value = value

    def get_state(self):
        return self.value

    def set_state(self, value):
        self.value = value


class Phase1SafetyTests(unittest.TestCase):
    def test_sc01_orphan_unregistered_receipt_blocks_instead_of_replaying(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run-sc01"
            init_run(
                run_dir,
                mode="resume",
                decision="test sc01 orphan receipt",
                deliverables=["receipt"],
                time_model="steady",
                with_reviews=False,
                policy_mode="standard",
            )
            key = "idem-sc01"
            rid = transaction_receipt_id(key)
            store = RunArtifactStore(run_dir)
            orphan_path = store.path_for(f"raw/{rid}.json")
            orphan_path.parent.mkdir(parents=True, exist_ok=True)
            orphan_path.write_text(
                json.dumps(
                    {
                        "schema": "approved-transaction-receipt/1",
                        "idempotency_key": key,
                        "target": "urf.p",
                        "step": "execute_solve",
                        "capability": "fluent-write",
                        "verdict": "EVIDENCE-COMPLETE",
                    }
                ),
                encoding="utf-8",
            )
            tx = ApprovedTransaction(
                run_dir,
                step_id="execute_solve",
                capability="fluent-write",
                checkpoint_adapter=_NoopAdapter(),
                policy_mode="standard",
            )
            with self.assertRaises(TransactionBlocked) as ctx:
                tx.execute(_DummyNode(), 0.2, target="urf.p", reason="sc01", idempotency_key=key)
            self.assertIn("orphan", str(ctx.exception).lower())

    def test_sc02_dispatched_warm_worker_failure_does_not_fallback_oneshot(self) -> None:
        class _DispatchedFailPool:
            def call_with_status(self, **kwargs):
                return None, False, True, "boom inside warm worker"

        def _forbid_oneshot(*args, **kwargs):
            raise AssertionError("one-shot fallback must not run when request was already dispatched")

        with mock.patch.object(adapter_base, "run_script", _forbid_oneshot), mock.patch.object(
            adapter_base, "_DEFAULT_RUN_SCRIPT", _forbid_oneshot
        ), mock.patch(
            "pyfluent_mcp_compat._worker_pool.get_worker_pool",
            return_value=_DispatchedFailPool(),
        ):
            payload, error, _ = adapter_base.run_child_module_file(
                interpreter_env="OMP_TEST_INTERPRETER",
                worker_file=Path("viz_runner.py"),
                params={"v": 1},
                timeout=10.0,
                interpreter_default=sys.executable,
            )
        self.assertIsNone(payload)
        self.assertIsNotNone(error)
        self.assertIn("boom inside warm worker", error["message"])

    def test_sc02_real_warm_worker_exception_reports_error_without_rerun(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            marker = Path(td) / "runs.txt"
            worker = Path(td) / "plot_runner.py"
            worker.write_text(
                f"from pathlib import Path\n"
                f"def run_plot_job(params):\n"
                f"    p = Path({str(marker)!r})\n"
                f"    with p.open('a') as f: f.write('1\\n')\n"
                f"    raise RuntimeError('deterministic failure')\n",
                encoding="utf-8",
            )
            pool = WarmWorkerPool()
            try:
                payload, used, dispatched, err = pool.call_with_status(
                    interpreter=Path(sys.executable),
                    worker_file=worker,
                    params={"v": 1},
                    timeout=30.0,
                    env={"PYTHONUTF8": "1"},
                )
            finally:
                pool.shutdown_all()
            self.assertIsNone(payload)
            self.assertFalse(used)
            self.assertTrue(dispatched)
            self.assertIn("deterministic failure", err or "")
            self.assertEqual(marker.read_text().splitlines(), ["1"])

    def test_sc04_concurrent_grant_revoke_and_revision_write_are_serialized(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run-sc04"
            init_run(
                run_dir,
                mode="resume",
                decision="test sc04 revoke",
                deliverables=["receipt"],
                time_model="steady",
                with_reviews=False,
                policy_mode="strict",
            )
            create_grant(run_dir, grantor="alice", scope="write-approved")
            tx = ApprovedTransaction(
                run_dir,
                step_id="execute_solve",
                capability="fluent-write",
                checkpoint_adapter=_NoopAdapter(),
            )
            stale_doc = json.loads((run_dir / ".evidence" / "run.json").read_text(encoding="utf-8"))
            tx._write_run_revision(stale_doc, 1)
            errors: list[BaseException] = []
            barrier = threading.Barrier(2)

            def _revoker() -> None:
                try:
                    barrier.wait()
                    revoke_grant(run_dir)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            def _writer() -> None:
                try:
                    barrier.wait()
                    for rev in range(2, 12):
                        tx._write_run_revision(stale_doc, rev)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            t1 = threading.Thread(target=_revoker)
            t2 = threading.Thread(target=_writer)
            t1.start()
            t2.start()
            t1.join()
            t2.join()
            self.assertEqual(errors, [])
            latest = json.loads((run_dir / ".evidence" / "run.json").read_text(encoding="utf-8"))
            self.assertEqual(latest["authorization"]["grant"]["status"], "revoked")
            self.assertEqual(latest["transaction_revision"], 11)

    def test_sc08_solver_event_logger_concurrent_seq_unique(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run-sc08"
            init_run(
                run_dir,
                mode="resume",
                decision="test sc08 events",
                deliverables=["receipt"],
                time_model="steady",
                with_reviews=False,
            )
            loggers = [SolverEventLogger(run_dir) for _ in range(4)]
            errors: list[BaseException] = []

            def worker(logger: SolverEventLogger) -> None:
                try:
                    for i in range(10):
                        logger.emit(phase="recovery", action="probe", target=f"t{i}")
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(lg,)) for lg in loggers]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            lines = (run_dir / ".evidence" / "events.jsonl").read_text(encoding="utf-8").splitlines()
            seqs = [json.loads(line)["seq"] for line in lines if line.strip()]
            self.assertEqual(len(seqs), len(set(seqs)))

    def test_sc01_commit_receipt_rolls_back_outputs_on_register_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run-sc01-rollback"
            init_run(
                run_dir,
                mode="resume",
                decision="test sc01 outputs rollback",
                deliverables=["receipt"],
                time_model="steady",
                with_reviews=False,
            )
            store = RunArtifactStore(run_dir)
            outputs_path = store.layout.control_path("outputs.json")
            before_exists = outputs_path.exists()
            before_bytes = outputs_path.read_bytes() if before_exists else None
            before_len = len(store._outputs)

            with mock.patch.object(
                store.layout,
                "register_artifact",
                side_effect=RuntimeError("manifest write failed"),
            ):
                with self.assertRaises(RuntimeError):
                    store.commit_receipt(
                        {"ok": True},
                        receipt_id="txn-rollback-check",
                        step="execute_solve",
                        tool="test_tool",
                    )

            self.assertFalse(store.path_for("raw/txn-rollback-check.json").exists())
            self.assertEqual(len(store._outputs), before_len)
            self.assertEqual(outputs_path.exists(), before_exists)
            if before_exists:
                self.assertEqual(outputs_path.read_bytes(), before_bytes)

    def test_sc03_lease_worker_expired_deadline_parks_idle(self) -> None:
        from pyfluent_mcp_compat._worker_pool import _close_proc

        pool = WarmWorkerPool()
        try:
            with mock.patch.object(pool, "_spawn_worker") as spawn_mock:
                fake_proc = mock.MagicMock()
                fake_proc.poll.return_value = None
                fake_proc.stdin = mock.MagicMock()
                fake_proc.stdout = mock.MagicMock()
                fake_proc.stderr = mock.MagicMock()
                spawn_mock.side_effect = lambda *a, **kw: (
                    time.sleep(0.05),
                    __import__(
                        "pyfluent_mcp_compat._worker_pool",
                        fromlist=["_WarmWorkerProcess"],
                    )._WarmWorkerProcess(key=("k", "w", "f"), proc=fake_proc, state="IDLE"),
                )[1]
                leased = pool._lease_worker(
                    Path(sys.executable),
                    Path("viz_runner.py"),
                    {"PYTHONUTF8": "1"},
                    timeout=0.01,
                )
                self.assertIsNone(leased)
                self.assertEqual(len(pool._workers), 1)
                parked = next(iter(pool._workers.values()))
                self.assertEqual(parked.state, "IDLE")
                _close_proc(fake_proc, graceful=False)
        finally:
            pool.shutdown_all()

    def test_sc05_approve_gate_tool_holds_run_transaction(self) -> None:
        import pyfluent_mcp_compat.tool_control as tool_control

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run-sc05"
            init_run(
                run_dir,
                mode="resume",
                decision="test sc05 lock",
                deliverables=["receipt"],
                time_model="steady",
                with_reviews=True,
            )
            entered: list[Path] = []
            orig_tx = tool_control.run_transaction

            class _SpyTx:
                def __init__(self, path):
                    entered.append(Path(path).resolve())
                    self._cm = orig_tx(path)

                def __enter__(self):
                    return self._cm.__enter__()

                def __exit__(self, *args):
                    return self._cm.__exit__(*args)

            with mock.patch.object(tool_control, "run_transaction", _SpyTx):
                res = asyncio.run(
                    tool_control.approve_gate_tool(str(run_dir), gate="delivery", action="request")
                )
            self.assertIn(run_dir.resolve(), entered)
            self.assertIsInstance(res, dict)

    def test_sc06_disconnect_clears_session_state(self) -> None:
        from pyfluent_mcp_compat.backend import CompatPyFluentBackend

        backend = CompatPyFluentBackend.__new__(CompatPyFluentBackend)
        backend._solver = None
        backend._journal_state = None
        backend._case_path = "/tmp/fake.cas.h5"
        backend._resilient_events = [{"event": "armed"}]

        disconnect_base = next(
            cls for cls in CompatPyFluentBackend.__mro__[1:] if "disconnect" in cls.__dict__
        )
        with mock.patch.object(
            disconnect_base,
            "disconnect",
            new=mock.AsyncMock(return_value={"status": "ok"}),
        ):
            res = asyncio.run(backend.disconnect())
        self.assertEqual(res["status"], "ok")
        self.assertIsNone(backend._case_path)
        self.assertEqual(backend._resilient_events, [])

    def test_sc09_set_workflow_phase_uses_phase_lock(self) -> None:
        from pyfluent_mcp_compat.server import CompatSolveMCP, set_workflow_phase_binding

        srv = CompatSolveMCP()
        setter = set_workflow_phase_binding(srv)
        active_tasks: set[int] = set()
        max_active_tasks = 0
        orig_list_tools = srv.list_tools

        async def yielding_list_tools(*args, **kwargs):
            nonlocal max_active_tasks
            tid = id(asyncio.current_task())
            active_tasks.add(tid)
            max_active_tasks = max(max_active_tasks, len(active_tasks))
            try:
                # Real await yield: without _phase_lock, both tasks overlap here.
                await asyncio.sleep(0.02)
                return await orig_list_tools(*args, **kwargs)
            finally:
                active_tasks.discard(tid)

        async def _run_both():
            with mock.patch.object(srv, "list_tools", side_effect=yielding_list_tools):
                return await asyncio.gather(
                    setter(phase="frame"),
                    setter(phase="all"),
                )

        results = asyncio.run(_run_both())
        self.assertEqual(max_active_tasks, 1)
        self.assertTrue(all(r.get("status") == "ok" for r in results))

    def test_sc03_pre_dispatch_timeout_keeps_healthy_worker_idle(self) -> None:
        from pyfluent_mcp_compat._worker_pool import _WarmWorkerProcess, _close_proc

        pool = WarmWorkerPool()
        fake_proc = mock.MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdin = mock.MagicMock()
        fake_proc.stdout = mock.MagicMock()
        fake_proc.stderr = mock.MagicMock()
        worker = _WarmWorkerProcess(key=("k", "w", "f"), proc=fake_proc, state="BUSY")
        pool._workers[worker.key] = worker
        try:
            with mock.patch.object(pool, "_lease_worker", return_value=worker), mock.patch.object(
                pool, "_drop_worker", side_effect=AssertionError("must not drop healthy worker")
            ):
                payload, used, dispatched, err = pool.call_with_status(
                    interpreter=Path(sys.executable),
                    worker_file=Path("viz_runner.py"),
                    params={"v": 1},
                    timeout=0.0,
                    env={"PYTHONUTF8": "1"},
                )
            self.assertIsNone(payload)
            self.assertFalse(used)
            self.assertFalse(dispatched)
            self.assertIsNone(err)
            self.assertEqual(worker.state, "IDLE")
            self.assertIs(pool._workers.get(worker.key), worker)
        finally:
            pool._workers.pop(worker.key, None)
            _close_proc(fake_proc, graceful=False)

    def test_sc14_refresh_human_views_concurrent_multi_run_index_preserves_all_rows(self) -> None:
        from omp_platform.human_summary import refresh_human_views

        with tempfile.TemporaryDirectory() as td:
            runs_dir = Path(td) / "runs"
            runs_dir.mkdir()
            run_dirs = []
            for idx in range(4):
                rd = runs_dir / f"case-task-1220-100{idx}"
                init_run(
                    rd,
                    mode="resume",
                    decision=f"test sc14 run {idx}",
                    deliverables=["receipt"],
                    time_model="steady",
                    with_reviews=False,
                )
                run_dirs.append(rd)
            errors: list[BaseException] = []

            def _worker(rd: Path, idx: int) -> None:
                try:
                    refresh_human_views(rd, runs_dir=runs_dir, status="running", summary=f"run-{idx}")
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=_worker, args=(rd, i)) for i, rd in enumerate(run_dirs)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            index_text = (runs_dir / "INDEX.md").read_text(encoding="utf-8")
            for rd in run_dirs:
                self.assertIn(rd.name, index_text)

    def test_seq_helper_respects_floor_and_existing_max(self) -> None:
        from omp_platform.solver_event_logger import next_event_seq

        with tempfile.TemporaryDirectory() as td:
            ev = Path(td) / "events.jsonl"
            ev.write_text('{"seq": 10}\n{"seq": 2}\nbad-json\n', encoding="utf-8")
            self.assertEqual(next_event_seq(ev), 11)
            self.assertEqual(next_event_seq(ev, floor=20), 21)

    def test_sc12_merge_transcript_capture_dedups_normalized_and_subsequence(self) -> None:
        from pyfluent_mcp_compat._transcript_fence import _merge_transcript_capture

        stdout = "  Mass Flow Rate   (kg/s)\nwarning: transient log\ninlet   1.2500\n"
        captured = "Mass Flow Rate (kg/s)\ninlet 1.2500\n"
        self.assertEqual(_merge_transcript_capture(stdout, captured), stdout)
        captured_with_tail = "inlet 1.2500\noutlet -1.2500\n"
        merged = _merge_transcript_capture(stdout, captured_with_tail)
        self.assertEqual(merged.count("inlet"), 1)
        self.assertIn("outlet -1.2500", merged)

    def test_sc07c_commit_receipt_runs_before_write_run_revision(self) -> None:
        from omp_platform.permission_grant import create_grant

        with tempfile.TemporaryDirectory() as td:
            run_dir = Path(td) / "run-sc07c"
            init_run(
                run_dir,
                mode="resume",
                decision="test sc07c ordering",
                deliverables=["receipt"],
                time_model="steady",
                with_reviews=False,
                policy_mode="strict",
            )
            create_grant(run_dir, grantor="alice", scope="write-approved")
            tx = ApprovedTransaction(
                run_dir,
                step_id="execute_solve",
                capability="fluent-write",
                checkpoint_adapter=_NoopAdapter(),
            )
            order: list[str] = []
            orig_commit = tx._commit
            orig_rev = tx._write_run_revision

            def spy_commit(*args, **kwargs):
                order.append("commit")
                return orig_commit(*args, **kwargs)

            def spy_rev(*args, **kwargs):
                order.append("revision")
                return orig_rev(*args, **kwargs)

            with mock.patch("omp_platform.approved_transaction.require_step"), mock.patch.object(
                tx, "_commit", side_effect=spy_commit
            ), mock.patch.object(tx, "_write_run_revision", side_effect=spy_rev):
                tx.execute(_DummyNode(0.3), 0.25, target="urf.p", reason="sc07c", idempotency_key="k-sc07c")
            self.assertEqual(order, ["commit", "revision"])

    def test_sc14_simulation_report_export_serializes_same_target_toctou(self) -> None:
        from types import SimpleNamespace
        from pyfluent_mcp_compat.server import CompatSolveMCP, simulation_report_binding

        with tempfile.TemporaryDirectory() as td:
            out_file = Path(td) / "report.pdf"
            srv = CompatSolveMCP()
            tool = simulation_report_binding(srv)
            calls = 0

            async def fake_run_code(snippet: str):
                nonlocal calls
                calls += 1
                await asyncio.sleep(0.02)
                out_file.write_bytes(b"%PDF-1.4")
                return SimpleNamespace(status="ok", stdout="exported", stderr="", return_value=None)

            async def _run():
                with mock.patch.object(
                    srv.backend, "run_code", side_effect=fake_run_code
                ), mock.patch("pyfluent_mcp_compat.server.require_connected_result", side_effect=lambda r: r):
                    return await asyncio.gather(
                        tool(action="export_pdf", report_name="r", output_path=str(out_file)),
                        tool(action="export_pdf", report_name="r", output_path=str(out_file)),
                    )

            r1, r2 = asyncio.run(_run())
            self.assertEqual(calls, 1)
            codes = sorted(str(r.get("error_code") or "ok") for r in (r1, r2))
            self.assertEqual(codes, ["ok", "output_exists"])


if __name__ == "__main__":
    unittest.main()

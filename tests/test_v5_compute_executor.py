"""D3 execution boundary and offline acceptance tests."""
from __future__ import annotations

import ast
from dataclasses import replace
from hashlib import sha256
from importlib.util import resolve_name
from pathlib import Path
import subprocess
import sys
from threading import Event
import unittest

from omp_platform.execution import (
    ExecutionError, ExecutionRequest, ExecutorCapabilities, JobState, LocalWorkstationExecutor,
    RemoteClusterContract, ResourceSpec, RunContext, RunOrchestrator, SimulatedClusterExecutor,
    TargetConstraint, WorkloadOutput, WorkloadRef,
)
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


SRC = Path(__file__).resolve().parents[1] / "src"
HOST = "a" * 64
OTHER = "b" * 64
LIMITS = ResourceSpec(1, 4, 2, 4096, 1)
CAPS = ExecutorCapabilities(HOST, LIMITS, 5, frozenset({3}), frozenset({"double"}), True)
TARGET = TargetConstraint(dimension=3, precision="double", required_host_fingerprint=HOST)
WORK = WorkloadRef("solve", "registered-v1", "1" * 64, {"mesh": "2" * 64}, ("result.dat",))
REQUEST = ExecutionRequest("run-1", WORK, LIMITS, TARGET, 5, "attempt-1")
CTX = RunContext("run-1", LIMITS, TARGET, 5, "attempt-1")
DIGESTS = {"result.dat": sha256(b"computed").hexdigest()}


def compute(request, cancelled):
    return WorkloadOutput(0, {"result.dat": b"computed"}, DIGESTS)


def cluster(runner=compute, **kwargs):
    observed = replace(CAPS, resources=replace(LIMITS, nodes=4))
    return SimulatedClusterExecutor(RemoteClusterContract(HOST), observed, runner, **kwargs)


class Adapter:
    def __init__(self, *, supported=True, evidence=True, readback=True):
        self.supported = supported
        self.evidence = evidence
        self.matches = readback
        self.decoded = []
        self.prepared = []

    def capabilities(self, target):
        return self.supported

    def prepare(self, plan, ctx):
        self.prepared.append(ctx.run_id)
        return plan

    def decode(self, result):
        self.decoded.append(result.job_id)
        return self.evidence

    def readback(self, result):
        if isinstance(self.matches, Exception):
            raise self.matches
        return self.matches


def dependencies(path):
    package = ".".join(path.parent.relative_to(SRC).parts)
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            module = resolve_name("." * node.level + (node.module or ""), package)
            yield module
            for alias in node.names:
                yield f"{module}.{alias.name}"


class IsolationTests(unittest.TestCase):
    def test_d3_01_04_transitive_imports_including_package_initializers(self):
        # Follow all local import prefixes, including 'from . import module'.
        pending = list((SRC / "omp_platform/execution").rglob("*.py"))
        self.assertTrue(pending)
        seen = set()
        while pending:
            path = pending.pop()
            if path in seen:
                continue
            seen.add(path)
            for name in dependencies(path):
                root = name.split(".")[0]
                if root in sys.stdlib_module_names:
                    continue
                self.assertEqual(root, "omp_platform", f"{path} imports {name}")
                prefix = SRC
                for part in name.split("."):
                    prefix /= part
                    for candidate in (prefix / "__init__.py", prefix.with_suffix(".py")):
                        if candidate.is_file():
                            pending.append(candidate)
        self.assertIn(SRC / "omp_platform/__init__.py", seen)
        self.assertIn(SRC / "omp_platform/verdicts.py", seen)

    def test_run_without_site_packages_or_sdk(self):
        code = """
import runpy, sys
sys.path.insert(0, sys.argv[1])
for name in ('ansys', 'pyfluent_mcp_compat', 'omp_fluent_mcp'):
    sys.modules[name] = None
ns = runpy.run_path(sys.argv[2])
exec('outcome = RunOrchestrator(Adapter(), cluster()).run(WORK, CTX)', ns)
assert ns['outcome'].verdict is ns['MECHANICAL_MAX_VERDICT'], ns['outcome']
"""
        child = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(SRC), str(Path(__file__).resolve())],
                               capture_output=True, timeout=20)
        self.assertEqual(child.returncode, 0, child.stderr)


class ExecutionTests(unittest.TestCase):
    def assertCode(self, code, fn, *args):
        with self.assertRaises(ExecutionError) as caught:
            fn(*args)
        self.assertEqual(caught.exception.code, code)

    def test_workload_has_no_command_channel_and_snapshots_inputs(self):
        for command in ("run --unsafe", "../escape", "solve;exit", "a|b"):
            self.assertCode("EXEC_INVALID_IDENTIFIER", lambda: replace(WORK, template_id=command))
        self.assertCode("EXEC_INVALID_DIGEST", lambda: replace(WORK, params_sha256="bad"))
        self.assertCode("EXEC_INVALID_WORKLOAD", lambda: replace(REQUEST, workload="run --unsafe"))
        inputs, outputs = dict(WORK.input_digests), list(WORK.expected_outputs)
        copy = replace(WORK, input_digests=inputs, expected_outputs=outputs)
        inputs.clear()
        outputs.clear()
        self.assertEqual(copy, WORK)
        with self.assertRaises(TypeError):
            copy.input_digests["new"] = OTHER

    def test_positive_finite_limits_and_timeout(self):
        for field in ("nodes", "ranks_per_node", "threads_per_rank", "memory_bytes", "gpus"):
            for invalid in (0, -1, True, 1.5, float("nan"), float("inf")):
                with self.subTest(field=field, invalid=invalid):
                    self.assertCode("EXEC_INVALID_RESOURCES", lambda: replace(LIMITS, **{field: invalid}))
        for invalid in (0, -1, True, float("nan"), float("inf"), 10**1000):
            self.assertCode("EXEC_INVALID_TIMEOUT", lambda: replace(REQUEST, timeout_s=invalid))

    def test_local_success_replay_and_key_collision(self):
        runs = []

        def runner(request, cancelled):
            runs.append(request.run_id)
            return compute(request, cancelled)

        executor = LocalWorkstationExecutor(CAPS, runner)
        job = executor.submit(REQUEST)
        self.assertEqual(job, executor.submit(REQUEST))
        result = executor.collect(job)
        self.assertEqual((result.state, result.exit_code, result.error_code), (JobState.SUCCEEDED, 0, None))
        self.assertEqual(result.output_digests, DIGESTS)
        self.assertEqual(result.receipt.input_digests, WORK.input_digests)
        self.assertEqual(executor.cancel(job).state, JobState.SUCCEEDED)
        self.assertEqual(job, executor.submit(REQUEST))
        self.assertCode("EXEC_IDEMPOTENCY_CONFLICT", executor.submit, replace(REQUEST, run_id="other"))
        self.assertEqual(runs, ["run-1"])

    def test_local_artifact_digests_and_exit_code(self):
        for output, code in [
            (WorkloadOutput(0, {}, {}), "EXEC_OUTPUT_MISMATCH"),
            (WorkloadOutput(0, {"result.dat": b"tampered"}, DIGESTS), "EXEC_OUTPUT_DIGEST_MISMATCH"),
            (WorkloadOutput(9, {}, {}), "EXEC_NONZERO_EXIT"),
            (WorkloadOutput(False, {}, {}), "EXEC_INVALID_EXIT_CODE"),
        ]:
            with self.subTest(code=code):
                executor = LocalWorkstationExecutor(CAPS, lambda *_: output)
                adapter = Adapter()
                outcome = RunOrchestrator(adapter, executor).run(WORK, CTX)
                self.assertEqual((outcome.verdict, outcome.error_code), (Verdict.FAIL, code))
                self.assertEqual(adapter.decoded, [])

    def test_local_timeout_and_cancel_signal_the_runner(self):
        for cancel in (True, False):
            started, observed = Event(), Event()

            def blocking(request, stopped):
                started.set()
                if stopped.wait(3):
                    observed.set()
                return compute(request, stopped)

            executor = LocalWorkstationExecutor(CAPS, blocking)
            job = executor.submit(replace(REQUEST, timeout_s=5 if cancel else 0.25))
            self.assertTrue(started.wait(2))
            self.assertEqual(executor.status(job).state, JobState.RUNNING)
            if cancel:
                self.assertEqual(executor.cancel(job).state, JobState.CANCELLED)
            result = executor.collect(job)
            self.assertTrue(observed.wait(2))
            self.assertEqual(result.state, JobState.CANCELLED if cancel else JobState.FAILED)
            self.assertEqual(result.error_code, "EXEC_CANCELLED" if cancel else "EXEC_TIMEOUT")
            self.assertIsNone(result.exit_code)
            self.assertIsNone(result.receipt)

    def test_d3_05_06_independent_host_pin(self):
        for invalid in (None, "", " ", "untrusted"):
            self.assertCode("EXEC_HOST_FINGERPRINT_REQUIRED", RemoteClusterContract, invalid)
        self.assertCode("EXEC_HOST_IDENTITY_MISMATCH", SimulatedClusterExecutor,
                        RemoteClusterContract(OTHER), CAPS, compute)
        request = replace(REQUEST, target=replace(TARGET, required_host_fingerprint=OTHER))
        self.assertCode("EXEC_HOST_IDENTITY_MISMATCH", cluster().submit, request)

    def test_cancelled_runner_retains_slot_and_queue_time_counts(self):
        started, release = Event(), Event()
        runs = []

        def slow_cleanup(request, stopped):
            runs.append(request.idempotency_key)
            if request == REQUEST:
                started.set()
                release.wait(4)
            return compute(request, stopped)

        executor = LocalWorkstationExecutor(CAPS, slow_cleanup)
        job = executor.submit(REQUEST)
        try:
            self.assertTrue(started.wait(2))
            executor.cancel(job)
            pending = executor.submit(replace(REQUEST, idempotency_key="solve:part:2", timeout_s=0.1))
            self.assertEqual(executor.collect(pending).error_code, "EXEC_TIMEOUT")
        finally:
            release.set()
        last = executor.submit(replace(REQUEST, idempotency_key="solve:part:3"))
        self.assertEqual(executor.collect(last).state, JobState.SUCCEEDED)
        self.assertEqual(executor.collect(job).state, JobState.CANCELLED)
        self.assertEqual(runs, ["attempt-1", "solve:part:3"])

    def test_admission_is_enforced_even_without_orchestrator(self):
        calls = []

        def runner(request, cancelled):
            calls.append(request)
            return compute(request, cancelled)

        for executor in (LocalWorkstationExecutor(CAPS, runner), cluster(runner)):
            for change in (dict(fluent_family="25.1"), dict(dimension=2), dict(precision="single"),
                           dict(required_sp=0)):
                target = replace(TARGET, **change)
                self.assertCode("EXEC_CAPABILITY_MISMATCH", executor.submit, replace(REQUEST, target=target))
            for field in ("nodes", "ranks_per_node", "threads_per_rank", "memory_bytes", "gpus"):
                resources = replace(LIMITS, **{field: 9999})
                self.assertCode("EXEC_RESOURCE_LIMIT", executor.submit, replace(REQUEST, resources=resources))
        unsafe = SimulatedClusterExecutor(RemoteClusterContract(HOST), replace(CAPS, isolation=False), runner)
        self.assertCode("EXEC_CAPABILITY_MISMATCH", unsafe.submit, REQUEST)
        for executor, adapter, code in [(unsafe, Adapter(), "EXEC_CAPABILITY_MISMATCH"),
                                        (cluster(runner), Adapter(supported=False), "EXEC_SOLVER_UNSUPPORTED")]:
            self.assertCode(code, RunOrchestrator(adapter, executor).run, WORK, CTX)
            self.assertFalse(adapter.prepared)
        self.assertEqual(calls, [])

    def test_multi_node_queue_cancellation_loss_and_replay(self):
        started = Event()
        runs = []

        def blocking(request, stopped):
            runs.append(request.run_id)
            if request.run_id == "run-1":
                started.set()
                stopped.wait(3)
            return compute(request, stopped)

        executor = cluster(blocking)
        request = replace(REQUEST, resources=replace(LIMITS, nodes=4))
        job = executor.submit(request)
        self.assertTrue(started.wait(2))
        queued = executor.submit(replace(request, run_id="run-2", idempotency_key="second"))
        self.assertEqual(executor.status(queued).state, JobState.QUEUED)
        self.assertEqual(executor.cancel(queued).state, JobState.CANCELLED)
        self.assertEqual(executor.mark_lost(job).state, JobState.LOST)
        self.assertEqual(executor.submit(request), job)
        self.assertEqual(executor.collect(job).error_code, "EXEC_LOST")
        last = executor.submit(replace(request, run_id="run-3", idempotency_key="third"))
        self.assertEqual(executor.collect(last).state, JobState.SUCCEEDED)
        self.assertEqual(executor.collect(job).state, JobState.LOST)
        self.assertEqual(runs, ["run-1", "run-3"])

    def test_d3_07_exit_zero_without_verified_receipt_is_unknown(self):
        for channel in (lambda r: None, lambda r: replace(r, verified=False)):
            adapter = Adapter()
            outcome = RunOrchestrator(adapter, cluster(receipt_channel=channel)).run(WORK, CTX)
            self.assertEqual(outcome.result.exit_code, 0)
            self.assertEqual(outcome.verdict, Verdict.UNKNOWN)
            self.assertEqual(outcome.error_code, "EXEC_RECEIPT_UNVERIFIED")
            self.assertEqual(adapter.decoded, [])

    def test_matched_sp_and_multi_node_target_complete(self):
        ctx = replace(CTX, target=replace(TARGET, required_sp=5), resources=replace(LIMITS, nodes=3))
        outcome = RunOrchestrator(Adapter(), cluster()).run(WORK, ctx)
        self.assertIs(outcome.verdict, MECHANICAL_MAX_VERDICT)
        self.assertEqual(outcome.result.host_fingerprint, HOST)

    def test_d3_08_reject_receipt_from_other_job_or_changed_binding(self):
        for field, wrong in [
            ("run_id", "different-run"), ("workload_id", "different-workload"), ("job_id", "stale"),
            ("input_digests", {"mesh": OTHER}), ("output_digests", {"result.dat": OTHER}),
            ("host_fingerprint", OTHER), ("template_id", "other"), ("params_sha256", OTHER),
        ]:
            with self.subTest(field=field):
                executor = cluster(receipt_channel=lambda r: replace(r, **{field: wrong}))
                adapter = Adapter()
                outcome = RunOrchestrator(adapter, executor).run(WORK, CTX)
                self.assertEqual(outcome.result.error_code, "EXEC_RECEIPT_MISMATCH")
                self.assertEqual((outcome.verdict, outcome.error_code), (Verdict.UNKNOWN, "EXEC_RECEIPT_MISMATCH"))
                self.assertFalse(adapter.decoded)

    def test_orchestrator_checks_even_if_executor_reports_no_error(self):
        class ReplayingExecutor(LocalWorkstationExecutor):
            def collect(self, job):
                result = super().collect(job)
                return replace(result, receipt=replace(result.receipt, run_id="stale"))

        adapter = Adapter()
        outcome = RunOrchestrator(adapter, ReplayingExecutor(CAPS, compute)).run(WORK, CTX)
        self.assertEqual(outcome.error_code, "EXEC_RECEIPT_MISMATCH")
        self.assertFalse(adapter.decoded)

    def test_only_positive_evidence_and_readback_reach_mechanical_ceiling(self):
        for adapter, error in [
            (Adapter(), None),
            (Adapter(evidence=False), "EXEC_EVIDENCE_FAILED"),
            (Adapter(readback=False), "EXEC_READBACK_FAILED"),
            (Adapter(readback="true"), "EXEC_READBACK_FAILED"),
            (Adapter(readback=OSError()), "EXEC_VERIFICATION_ERROR"),
        ]:
            with self.subTest(error=error):
                outcome = RunOrchestrator(adapter, cluster()).run(WORK, CTX)
                self.assertEqual(outcome.result.state, JobState.SUCCEEDED)
                self.assertEqual(outcome.error_code, error)
                if error:
                    self.assertIn(outcome.verdict, (Verdict.FAIL, Verdict.UNKNOWN))
                else:
                    self.assertIs(outcome.verdict, MECHANICAL_MAX_VERDICT)
                    self.assertEqual(adapter.decoded, [outcome.result.job_id])

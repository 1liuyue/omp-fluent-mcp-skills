"""In-process scheduler for trusted, cooperative runners. No command or environment channel."""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from hashlib import sha256
from threading import Event, Lock, Thread, Timer
from time import monotonic
from types import MappingProxyType
from typing import Protocol
from uuid import uuid4

from .ports import (
    ExecutionError, ExecutionReceipt, ExecutionRequest, ExecutionResult, ExecutorCapabilities,
    JobHandle, JobSnapshot, JobState, receipt_error,
)


@dataclass(frozen=True, slots=True)
class WorkloadOutput:
    exit_code: int
    artifacts: Mapping[str, bytes]
    declared_digests: Mapping[str, str]

    def __post_init__(self):
        object.__setattr__(self, "artifacts", MappingProxyType(dict(self.artifacts)))
        object.__setattr__(self, "declared_digests", MappingProxyType(dict(self.declared_digests)))


class WorkloadRunner(Protocol):
    """Run a registered template and stop promptly when cancellation is signalled."""
    def __call__(self, request: ExecutionRequest, cancelled: Event) -> WorkloadOutput: ...


@dataclass
class _Job:
    request: ExecutionRequest
    handle: JobHandle = field(default_factory=lambda: JobHandle(uuid4().hex))
    stopped: Event = field(default_factory=Event)
    finished: Event = field(default_factory=Event)
    state: JobState = JobState.QUEUED
    result: ExecutionResult | None = None
    timer: Timer = field(init=False)
    deadline: float = field(init=False)


class _QueuedExecutor:
    """FIFO reservations for the whole allocation. A cancelled runner retains its slot until it exits."""
    def __init__(self, capabilities: ExecutorCapabilities, runner: WorkloadRunner):
        self._caps = capabilities
        self._runner = runner
        self._lock = Lock()
        self._jobs: dict[JobHandle, _Job] = {}
        self._keys: dict[str, _Job] = {}
        self._queue: deque[_Job] = deque()
        self._busy = False

    def capabilities(self) -> ExecutorCapabilities:
        return self._caps

    def _admit(self, request: ExecutionRequest) -> None:
        self.capabilities().require(request.target, request.resources)

    def submit(self, request: ExecutionRequest) -> JobHandle:
        self._admit(request)
        with self._lock:
            previous = self._keys.get(request.idempotency_key)
            if previous is not None:
                if previous.request != request:
                    raise ExecutionError("EXEC_IDEMPOTENCY_CONFLICT")
                return previous.handle
            job = _Job(request)
            job.deadline = monotonic() + request.timeout_s
            job.timer = Timer(request.timeout_s, self._stop, (job.handle, JobState.FAILED, "EXEC_TIMEOUT"))
            job.timer.daemon = True
            self._jobs[job.handle] = self._keys[request.idempotency_key] = job
            self._queue.append(job)
            try:
                job.timer.start()
                if not self._busy:
                    Thread(target=self._drain, daemon=True).start()
                    self._busy = True
            except RuntimeError:
                self._queue.pop()
                self._finish(job, self._failure(job, "EXEC_SCHEDULER_UNAVAILABLE"))
            return job.handle

    def status(self, job: JobHandle) -> JobSnapshot:
        with self._lock:
            return JobSnapshot(job.job_id, self._jobs[job].state)

    def collect(self, job: JobHandle) -> ExecutionResult:
        with self._lock:
            entry = self._jobs[job]
        entry.finished.wait()
        assert entry.result is not None
        return entry.result

    def cancel(self, job: JobHandle) -> JobSnapshot:
        return self._stop(job, JobState.CANCELLED, "EXEC_CANCELLED")

    def _stop(self, handle: JobHandle, state: JobState, code: str) -> JobSnapshot:
        with self._lock:
            job = self._jobs[handle]
            if not job.state.terminal:
                job.stopped.set()
                self._finish(job, self._failure(job, code, state))
            return JobSnapshot(handle.job_id, job.state)

    def _failure(self, job: _Job, code: str, state: JobState = JobState.FAILED,
                 exit_code: int | None = None) -> ExecutionResult:
        return ExecutionResult(job.handle.job_id, state, exit_code, self._caps.host_fingerprint, None, {}, code)

    def _finish(self, job: _Job, result: ExecutionResult) -> None:
        job.timer.cancel()
        job.state = result.state
        job.result = result
        job.finished.set()

    def _drain(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._busy = False
                    return
                job = self._queue.popleft()
                if job.state.terminal:
                    continue
                if monotonic() >= job.deadline:
                    self._finish(job, self._failure(job, "EXEC_TIMEOUT"))
                    continue
                job.state = JobState.RUNNING
            try:
                output = self._runner(job.request, job.stopped)
                result = self._verify(job, output)
            except Exception:
                result = self._failure(job, "EXEC_RUNNER_ERROR")
            with self._lock:
                if not job.state.terminal:
                    if monotonic() >= job.deadline:
                        result = self._failure(job, "EXEC_TIMEOUT")
                    self._finish(job, result)

    def _verify(self, job: _Job, output: WorkloadOutput) -> ExecutionResult:
        if type(output.exit_code) is not int:
            return self._failure(job, "EXEC_INVALID_EXIT_CODE")
        if output.exit_code != 0:
            return self._failure(job, "EXEC_NONZERO_EXIT", exit_code=output.exit_code)
        if (output.artifacts.keys() != set(job.request.workload.expected_outputs)
                or any(not isinstance(data, bytes) for data in output.artifacts.values())):
            return self._failure(job, "EXEC_OUTPUT_MISMATCH", exit_code=0)
        digests = {name: sha256(data).hexdigest() for name, data in output.artifacts.items()}
        if digests != output.declared_digests:
            return self._failure(job, "EXEC_OUTPUT_DIGEST_MISMATCH", exit_code=0)
        receipt = self._receipt(job.handle, job.request, MappingProxyType(digests))
        result = ExecutionResult(job.handle.job_id, JobState.SUCCEEDED, 0, self._caps.host_fingerprint,
                                 receipt, digests)
        return replace(result, error_code=receipt_error(job.request, job.handle, result))

    def _receipt(self, job: JobHandle, request: ExecutionRequest,
                 digests: Mapping[str, str]) -> ExecutionReceipt | None:
        workload = request.workload
        return ExecutionReceipt(job.job_id, request.run_id, workload.workload_id, workload.template_id,
                                workload.params_sha256, workload.input_digests, digests,
                                self._caps.host_fingerprint, verified=True)


class LocalWorkstationExecutor(_QueuedExecutor):
    def __init__(self, capabilities: ExecutorCapabilities, runner: WorkloadRunner):
        if capabilities.resources.nodes != 1:
            raise ExecutionError("EXEC_RESOURCE_LIMIT")
        super().__init__(capabilities, runner)

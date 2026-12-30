"""Solver-neutral execution contracts. Only a trusted executor may attest a receipt."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
import re
from threading import TIMEOUT_MAX
import time
from types import MappingProxyType
from typing import Protocol

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


class ExecutionError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _identifier(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", value):
        raise ExecutionError("EXEC_INVALID_IDENTIFIER")


def _sha256(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def require_fingerprint(value: str | None) -> None:
    if not _sha256(value):
        raise ExecutionError("EXEC_HOST_FINGERPRINT_REQUIRED")


@dataclass(frozen=True, slots=True)
class ResourceSpec:
    nodes: int
    ranks_per_node: int
    threads_per_rank: int
    memory_bytes: int
    gpus: int

    def __post_init__(self):
        if any(type(n) is not int or n <= 0 for n in self.limits()):
            raise ExecutionError("EXEC_INVALID_RESOURCES")

    def limits(self) -> tuple[int, ...]:
        return self.nodes, self.ranks_per_node, self.threads_per_rank, self.memory_bytes, self.gpus


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetConstraint:
    fluent_family: str = "24.2"
    dimension: int
    precision: str
    required_host_fingerprint: str
    required_sp: int | None = None
    require_isolation: bool = True

    def __post_init__(self):
        require_fingerprint(self.required_host_fingerprint)
        if (not isinstance(self.fluent_family, str)
                or type(self.dimension) is not int or self.dimension not in (2, 3)
                or self.precision not in ("single", "double")
                or type(self.require_isolation) is not bool
                or self.required_sp is not None and (type(self.required_sp) is not int or self.required_sp < 0)):
            raise ExecutionError("EXEC_INVALID_TARGET")


@dataclass(frozen=True, slots=True)
class ExecutorCapabilities:
    host_fingerprint: str
    resources: ResourceSpec
    service_pack: int
    dimensions: frozenset[int]
    precisions: frozenset[str]
    isolation: bool
    fluent_family: str = "24.2"

    def __post_init__(self):
        require_fingerprint(self.host_fingerprint)
        object.__setattr__(self, "dimensions", frozenset(self.dimensions))
        object.__setattr__(self, "precisions", frozenset(self.precisions))
        if (not isinstance(self.resources, ResourceSpec) or not isinstance(self.fluent_family, str)
                or type(self.service_pack) is not int or self.service_pack < 0
                or any(type(d) is not int or d not in (2, 3) for d in self.dimensions)
                or not self.precisions <= {"single", "double"} or type(self.isolation) is not bool):
            raise ExecutionError("EXEC_INVALID_CAPABILITIES")

    def require(self, target: TargetConstraint, resources: ResourceSpec) -> None:
        if self.host_fingerprint != target.required_host_fingerprint:
            raise ExecutionError("EXEC_HOST_IDENTITY_MISMATCH")
        if (target.fluent_family != "24.2" or self.fluent_family != target.fluent_family
                or target.dimension not in self.dimensions or target.precision not in self.precisions
                or target.required_sp is not None and self.service_pack != target.required_sp
                or target.require_isolation and not self.isolation):
            raise ExecutionError("EXEC_CAPABILITY_MISMATCH")
        if any(n > cap for n, cap in zip(resources.limits(), self.resources.limits(), strict=True)):
            raise ExecutionError("EXEC_RESOURCE_LIMIT")


@dataclass(frozen=True, slots=True)
class WorkloadRef:
    """Logical names only. The runner resolves templates and immutable inputs."""
    workload_id: str
    template_id: str
    params_sha256: str
    input_digests: Mapping[str, str]
    expected_outputs: tuple[str, ...]

    def __post_init__(self):
        _identifier(self.workload_id)
        _identifier(self.template_id)
        if isinstance(self.expected_outputs, str):
            raise ExecutionError("EXEC_INVALID_OUTPUTS")
        outputs = tuple(self.expected_outputs)
        inputs = dict(self.input_digests)
        if not outputs or len(outputs) != len(set(outputs)):
            raise ExecutionError("EXEC_INVALID_OUTPUTS")
        for name in (*inputs, *outputs):
            _identifier(name)
        if not _sha256(self.params_sha256) or not all(map(_sha256, inputs.values())):
            raise ExecutionError("EXEC_INVALID_DIGEST")
        object.__setattr__(self, "input_digests", MappingProxyType(inputs))
        object.__setattr__(self, "expected_outputs", outputs)


@dataclass(frozen=True, slots=True)
class RunContext:
    run_id: str
    resources: ResourceSpec
    target: TargetConstraint
    timeout_s: float
    idempotency_key: str

    def __post_init__(self):
        _identifier(self.run_id)
        if not isinstance(self.resources, ResourceSpec) or not isinstance(self.target, TargetConstraint):
            raise ExecutionError("EXEC_INVALID_CONTEXT")
        # Segmented solves use keys of the form <parent>:part:<number>.
        if not isinstance(self.idempotency_key, str) or not self.idempotency_key.strip():
            raise ExecutionError("EXEC_INVALID_IDEMPOTENCY_KEY")
        if type(self.timeout_s) not in (int, float) or not 0 < self.timeout_s <= TIMEOUT_MAX:
            raise ExecutionError("EXEC_INVALID_TIMEOUT")


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    run_id: str
    workload: WorkloadRef
    resources: ResourceSpec
    target: TargetConstraint
    timeout_s: float
    idempotency_key: str

    def __post_init__(self):
        RunContext(self.run_id, self.resources, self.target, self.timeout_s, self.idempotency_key)
        if not isinstance(self.workload, WorkloadRef):
            raise ExecutionError("EXEC_INVALID_WORKLOAD")


class JobState(StrEnum):
    SUBMITTED = "submitted"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    LOST = "lost"

    @property
    def terminal(self) -> bool:
        return self not in (self.SUBMITTED, self.QUEUED, self.RUNNING)


@dataclass(frozen=True, slots=True)
class JobHandle:
    job_id: str


@dataclass(frozen=True, slots=True)
class JobSnapshot:
    job_id: str
    state: JobState


@dataclass(frozen=True, slots=True)
class ExecutionReceipt:
    job_id: str
    run_id: str
    workload_id: str
    template_id: str
    params_sha256: str
    input_digests: Mapping[str, str]
    output_digests: Mapping[str, str]
    host_fingerprint: str
    verified: bool = False  # Set only by the trusted transport, never from a wire flag.

    def __post_init__(self):
        object.__setattr__(self, "input_digests", MappingProxyType(dict(self.input_digests)))
        object.__setattr__(self, "output_digests", MappingProxyType(dict(self.output_digests)))


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    job_id: str
    state: JobState
    exit_code: int | None
    host_fingerprint: str
    receipt: ExecutionReceipt | None
    output_digests: Mapping[str, str]
    error_code: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "output_digests", MappingProxyType(dict(self.output_digests)))


def receipt_error(request: ExecutionRequest, job: JobHandle, result: ExecutionResult) -> str | None:
    receipt = result.receipt
    workload = request.workload
    if result.job_id != job.job_id or result.host_fingerprint != request.target.required_host_fingerprint:
        return "EXEC_RECEIPT_MISMATCH"
    if not isinstance(receipt, ExecutionReceipt):
        return "EXEC_RECEIPT_UNVERIFIED"
    if (receipt.job_id != job.job_id or receipt.run_id != request.run_id
            or receipt.workload_id != workload.workload_id or receipt.template_id != workload.template_id
            or receipt.params_sha256 != workload.params_sha256 or receipt.input_digests != workload.input_digests
            or receipt.host_fingerprint != result.host_fingerprint or receipt.output_digests != result.output_digests
            or result.output_digests.keys() != set(workload.expected_outputs)
            or not all(map(_sha256, result.output_digests.values()))):
        return "EXEC_RECEIPT_MISMATCH"
    return None if receipt.verified is True else "EXEC_RECEIPT_UNVERIFIED"


class ComputeExecutor(Protocol):
    def capabilities(self) -> ExecutorCapabilities: ...
    def submit(self, request: ExecutionRequest) -> JobHandle: ...
    def status(self, job: JobHandle) -> JobSnapshot: ...
    def cancel(self, job: JobHandle) -> JobSnapshot: ...
    def collect(self, job: JobHandle) -> ExecutionResult: ...


class SolverAdapter(Protocol):
    """Only explicit affirmative evidence and readback checks authorize completion."""
    def capabilities(self, target: TargetConstraint) -> bool: ...
    def prepare(self, plan: object, ctx: RunContext) -> WorkloadRef: ...
    def decode(self, result: ExecutionResult) -> bool: ...
    def readback(self, result: ExecutionResult) -> bool: ...


@dataclass(frozen=True, slots=True)
class RunOutcome:
    verdict: Verdict
    error_code: str | None
    result: ExecutionResult | None = None


class RunOrchestrator:
    def __init__(self, adapter: SolverAdapter, executor: ComputeExecutor):
        self.adapter = adapter
        self.executor = executor

    def run(self, plan: object, ctx: RunContext) -> RunOutcome:
        self.executor.capabilities().require(ctx.target, ctx.resources)
        if self.adapter.capabilities(ctx.target) is not True:
            raise ExecutionError("EXEC_SOLVER_UNSUPPORTED")
        workload = self.adapter.prepare(plan, ctx)
        request = ExecutionRequest(ctx.run_id, workload, ctx.resources, ctx.target, ctx.timeout_s, ctx.idempotency_key)
        job = self.executor.submit(request)
        deadline = time.monotonic() + ctx.timeout_s
        while True:
            snapshot = self.executor.status(job)
            if snapshot.job_id != job.job_id:
                return RunOutcome(Verdict.UNKNOWN, "EXEC_RECEIPT_MISMATCH")
            if snapshot.state.terminal:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self.executor.cancel(job)
                return RunOutcome(Verdict.UNKNOWN, "EXEC_TIMEOUT")
            time.sleep(min(0.01, remaining))

        result = self.executor.collect(job)
        if result.job_id != job.job_id or result.state != snapshot.state:
            return RunOutcome(Verdict.UNKNOWN, "EXEC_RECEIPT_MISMATCH", result)
        if result.state is not JobState.SUCCEEDED or type(result.exit_code) is not int or result.exit_code != 0:
            verdict = Verdict.UNKNOWN if result.state is JobState.LOST else Verdict.FAIL
            return RunOutcome(verdict, result.error_code or "EXEC_NOT_SUCCEEDED", result)
        error = receipt_error(request, job, result) or result.error_code
        if error is not None:
            return RunOutcome(Verdict.UNKNOWN, error, result)
        try:
            if self.adapter.decode(result) is not True:
                return RunOutcome(Verdict.FAIL, "EXEC_EVIDENCE_FAILED", result)
            if self.adapter.readback(result) is not True:
                return RunOutcome(Verdict.FAIL, "EXEC_READBACK_FAILED", result)
        except Exception:
            return RunOutcome(Verdict.UNKNOWN, "EXEC_VERIFICATION_ERROR", result)
        return RunOutcome(MECHANICAL_MAX_VERDICT, None, result)

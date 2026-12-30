"""Offline 24.2 cluster contract. The configured pin is independent of the observed host."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .local_executor import WorkloadRunner, _QueuedExecutor
from .ports import (
    ExecutionError, ExecutionReceipt, ExecutionRequest, ExecutorCapabilities, JobHandle,
    JobSnapshot, JobState, require_fingerprint,
)


@dataclass(frozen=True, slots=True)
class RemoteClusterContract:
    host_fingerprint: str | None = None

    def __post_init__(self):
        require_fingerprint(self.host_fingerprint)

    def authenticate(self, observed: ExecutorCapabilities) -> None:
        if self.host_fingerprint != observed.host_fingerprint:
            raise ExecutionError("EXEC_HOST_IDENTITY_MISMATCH")

    def negotiate(self, observed: ExecutorCapabilities, request: ExecutionRequest) -> None:
        self.authenticate(observed)
        observed.require(request.target, request.resources)


class SimulatedClusterExecutor(_QueuedExecutor):
    """One multi-node allocation. The optional receipt channel simulates loss or tampering."""
    def __init__(self, contract: RemoteClusterContract, observed: ExecutorCapabilities, runner: WorkloadRunner,
                 *, receipt_channel: Callable[[ExecutionReceipt], ExecutionReceipt | None] | None = None):
        contract.authenticate(observed)
        super().__init__(observed, runner)
        self._contract = contract
        self._channel = receipt_channel

    def _admit(self, request: ExecutionRequest) -> None:
        self._contract.negotiate(self.capabilities(), request)

    def mark_lost(self, job: JobHandle) -> JobSnapshot:
        return self._stop(job, JobState.LOST, "EXEC_LOST")

    def _receipt(self, job: JobHandle, request: ExecutionRequest,
                 digests: Mapping[str, str]) -> ExecutionReceipt | None:
        receipt = super()._receipt(job, request, digests)
        if self._channel is None or receipt is None:
            return receipt
        return self._channel(receipt)

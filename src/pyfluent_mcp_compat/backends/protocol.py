"""Formal protocol contract shared by Fake, Unavailable, and live PyFluent backends."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from omp_platform.tx.case_spec_ir import CompiledTransactionPlan


@runtime_checkable
class FluentBackendProtocol(Protocol):
    """Minimal deep interface required by OmpMcpServer and SagaExecutor."""

    connected: bool

    @property
    def backend_name(self) -> str:
        """Stable identifier such as 'fake-fluent-m0', 'pyfluent-24.2', or 'unavailable'."""

    @property
    def backend_status(self) -> str:
        """Honest readiness state: 'available' | 'simulated' | 'unavailable'."""

    def connect(self, *, dimension: int | None = None, processor_count: int | None = None,
                work_dir: Path | None = None) -> dict[str, Any]:
        """Connect or launch an owned solver session."""

    def disconnect(self) -> dict[str, Any]:
        """Cleanly exit only the solver session owned by this backend instance."""

    def read_state(self) -> dict[str, Any]:
        """Read current solver state snapshot."""

    def checkpoint(self, label: str) -> str:
        """Persist a restorable checkpoint and return its opaque reference."""

    def source_checkpoint(self, label: str) -> str:
        """Take a checkpoint suitable for a first load or a populated solver."""

    def solve_plan(self, plan: CompiledTransactionPlan, authorize_step: Any) -> None:
        """Execute an approved steady-flow schedule and verify the reloaded solution."""

    def apply_plan(self, plan: CompiledTransactionPlan) -> None:
        """Execute the exact operations bound to the preview."""

    def readback(self, keys: list[str]) -> dict[str, Any]:
        """Read back specific keys for post-apply Saga verification."""

    def rollback(self, checkpoint_ref: str) -> dict[str, Any]:
        """Restore a previous checkpoint and report {'verified': bool, ...}."""

    def save_case_data(self, final_dir: Path) -> tuple[Path, Path]:
        """Write final .cas.h5 and .dat.h5 artifacts under final_dir."""

    def reload_case_data(self, cas_path: Path, dat_path: Path) -> dict[str, Any]:
        """Reload persisted case/data artifacts and report integrity status."""

"""Formal protocol contract shared by Fake, Unavailable, and live PyFluent backends."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from omp_platform.tx.execution import SolverBackendProtocol


@runtime_checkable
class FluentBackendProtocol(SolverBackendProtocol, Protocol):
    """Minimal deep interface required by OmpMcpServer and SagaExecutor."""

    def connect(self, *, dimension: int | None = None, processor_count: int | None = None,
                work_dir: Path | None = None) -> dict[str, Any]:
        """Connect or launch an owned solver session."""

    def disconnect(self) -> dict[str, Any]:
        """Cleanly exit only the solver session owned by this backend instance."""

    def read_state(self) -> dict[str, Any]:
        """Read current solver state snapshot."""

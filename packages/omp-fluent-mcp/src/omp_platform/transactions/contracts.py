"""Checkpoint capabilities, payloads and verification types. No solver access."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Mapping, Protocol, runtime_checkable

import numpy as np


def _jsonable(value: Any) -> Any:
    """Coerce solver values into strict-JSON evidence without losing their shape."""
    if isinstance(value, np.ndarray):
        return _jsonable(value.tolist())
    if isinstance(value, np.generic):
        return _jsonable(value.item())
    if isinstance(value, float):
        return value if math.isfinite(value) else repr(value)
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    return repr(value)


@dataclass(frozen=True)
class CheckpointRef:
    """Identity of one checkpoint armed before a Fluent Write."""

    mode: str
    name: str
    identity: str
    journal_seq: int | None = None
    include_data: bool | None = None
    created_utc: str | None = None
    armed_utc: str | None = None
    restores_solution: bool | None = None
    restores_mesh: bool | None = None
    disclosure: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "name": self.name,
            "identity": self.identity,
            "journal_seq": self.journal_seq,
            "include_data": self.include_data,
            "created_utc": self.created_utc,
            "armed_utc": self.armed_utc,
            "restores_solution": self.restores_solution,
            "restores_mesh": self.restores_mesh,
            "disclosure": self.disclosure,
            "detail": _jsonable(dict(self.detail)),
        }


@dataclass(frozen=True)
class RollbackProof:
    """Evidence that a failed Fluent Write was rolled back, or was not."""

    attempted: bool
    restored: bool | None
    identity: str | None = None
    mode: str | None = None
    restored_utc: str | None = None
    observed: Any = None
    before_restored: bool | None = None
    error: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        """True only when a restore was attempted and explicitly proven."""
        return bool(self.attempted and self.restored is True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempted": self.attempted,
            "restored": self.restored,
            "ok": self.ok,
            "identity": self.identity,
            "mode": self.mode,
            "restored_utc": self.restored_utc,
            "observed": _jsonable(self.observed),
            "before_restored": self.before_restored,
            "error": self.error,
            "detail": _jsonable(dict(self.detail)),
        }


@dataclass(frozen=True)
class ValidationOutcome:
    """Result of static validation, which runs before any checkpoint or write."""

    valid: bool
    detail: Mapping[str, Any] = field(default_factory=dict)
    error: str | None = None


@dataclass(frozen=True)
class VerificationOutcome:
    """Result of one bounded post-write verification probe."""

    performed: bool
    healthy: bool
    reason: str | None = None
    detail: Mapping[str, Any] = field(default_factory=dict)


@runtime_checkable
class CheckpointAdapter(Protocol):
    """Checkpoint/rollback mechanics supplied by a solver session.

    ``arm`` and ``rollback`` may return either direct values or awaitables; the
    lifecycle awaits them through :func:`_maybe_await`. ``restores_solution``
    declares whether the checkpoint can restore solution data, so a
    setup-only snapshot can never stand in for a solution rollback.
    """

    mode: str
    restores_solution: bool

    def arm(self, *, transaction_id: str) -> Any:
        """Write a restorable checkpoint and return its identity."""

    def rollback(self, checkpoint: CheckpointRef) -> Any:
        """Restore the armed checkpoint or raise."""


@runtime_checkable
class WriteOperation(Protocol):
    """One Fluent Write bound to the canonical Approved Transaction lifecycle.

    Every method may return a direct value or an awaitable, which is how a
    backend's ``validate_code`` / ``run_code`` mechanics are awaited without a
    second transaction implementation.
    """

    requires_solution_rollback: bool

    def before(self) -> Any:
        """Read the state/observation that rollback will restore."""

    def apply(self) -> Any:
        """Perform the write."""

    def readback(self) -> Any:
        """Read the state that must match the requested value."""

    def requested(self) -> Any:
        """Return the requested value recorded in the receipt."""

    def readback_matches(self, observed: Any) -> Any:
        """Return True when the observed readback satisfies the request."""



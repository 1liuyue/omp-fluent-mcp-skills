"""The only run-bound lifecycle for a Fluent Write.

An Approved Transaction combines, in one place, the checks and mechanics a
solver write must pass: the frozen Workflow Step and its capability, the active
Permission Grant (revalidated before the write and before the commit), an armed
checkpoint, the write itself, a strict readback, rollback on any failure, an
idempotency key that cannot reapply a completed write, process-local and
cross-process write contention, and one canonical Evidence Receipt persisted
through :meth:`RunArtifactStore.commit_receipt`.

Checkpoint and rollback mechanics live behind :class:`CheckpointAdapter` so a
resilient Fluent session can supply them without this module knowing PyFluent.
A resilient checkpoint restores solution data; a CaseSnapshot checkpoint is
setup/settings-only, discloses that the mesh and ``.dat.h5`` fields are not
restored, and is refused for writes that need a solution rollback. When no
adapter is available the transaction fails closed before the write.

:meth:`ApprovedTransaction.execute_async` is the one lifecycle for both a
synchronous settings node and an async backend write operation; the backend's
``validate_code`` / ``run_code`` / resilient-control / snapshot mechanics are
awaited through a :class:`WriteOperation`, never reimplemented here.

The Mechanical Verdict is capped at ``EVIDENCE-COMPLETE``: this module proves
that evidence exists for the transaction, never that the physics is correct.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
import asyncio
import hashlib
import inspect
import json
import math
import os
from pathlib import Path
import threading
from typing import Any, Callable, Iterator, Mapping, NoReturn, Protocol, runtime_checkable
from uuid import uuid4

import numpy as np

from .evidence_io import RunArtifactStore, resolve_run_dir
from .permission_grant import require_grant
from .verdicts import BLOCKED, EVIDENCE_COMPLETE, FAIL
from .workflow_steps import StepRequirementError, require_step

RECEIPT_SCHEMA = "approved-transaction-receipt/1"
RECEIPT_TOOL = "approved_transaction"

#: Disclosed whenever a CaseSnapshot is the only armed checkpoint: a snapshot
#: captures setup/settings, not the mesh or the solution fields in ``.dat.h5``.
SNAPSHOT_ROLLBACK_DISCLOSURE = (
    "CaseSnapshot restores setup and settings only: the mesh and the .dat.h5 "
    "solution fields are not restored. Connect with resilient_mode=True for "
    "solution-data rollback."
)


async def _maybe_await(value: Any) -> Any:
    """Await a solver-provided callable only when it returned an awaitable."""
    if inspect.isawaitable(value):
        return await value
    return value


def _run_coroutine_sync(coro: Any) -> Any:
    """Drive the canonical async lifecycle from a synchronous caller.

    A running event loop in the calling thread cannot be re-entered, so the
    coroutine is driven on a dedicated thread there instead of failing.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    box: dict[str, Any] = {}

    def _runner() -> None:
        try:
            box["value"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            box["error"] = exc

    thread = threading.Thread(target=_runner, name="approved-transaction-sync")
    thread.start()
    thread.join()
    if "error" in box:
        raise box["error"]
    return box.get("value")


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _epoch_utc(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
    except (OverflowError, OSError, ValueError):
        return None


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


def states_equal(observed: Any, requested: Any) -> bool:
    """Compare a readback against the requested value without coercing types."""
    if isinstance(observed, np.ndarray) or isinstance(requested, np.ndarray):
        try:
            return bool(np.array_equal(np.asarray(observed), np.asarray(requested), equal_nan=True))
        except Exception:
            return False
    try:
        result = observed == requested
    except Exception:
        return False
    if isinstance(result, np.ndarray):
        return bool(result.all())
    return bool(result)


def transaction_receipt_id(idempotency_key: str) -> str:
    """Return the stable receipt ID that records one idempotency key."""
    key = str(idempotency_key)
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]
    slug = "".join(
        char if char.isalnum() or char in "._-" else "-" for char in key
    )[:40].strip(".-")
    return f"txn-{slug or 'key'}-{digest}"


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


def _as_validation_outcome(value: Any) -> ValidationOutcome | None:
    """Normalize a validation result, defaulting to invalid on unknown shapes."""
    if value is None or isinstance(value, ValidationOutcome):
        return value
    if isinstance(value, Mapping):
        valid = (
            bool(value.get("valid"))
            if "valid" in value
            else str(value.get("status", "")).lower() == "ok"
        )
        error = None if valid else str(
            value.get("message") or value.get("error") or "static validation failed"
        )
        return ValidationOutcome(valid=valid, detail=dict(value), error=error)
    valid = bool(getattr(value, "valid", False))
    return ValidationOutcome(
        valid=valid,
        detail=_checkpoint_detail(value),
        error=None if valid else "static validation returned an unsupported result",
    )


def _adapter_restores_solution(adapter: Any) -> bool:
    return bool(getattr(adapter, "restores_solution", True))


def _adapter_disclosure(adapter: Any) -> str | None:
    disclosure = getattr(adapter, "disclosure", None)
    return str(disclosure) if disclosure else None


class _SettingWrite:
    """Bind a synchronous settings node to the WriteOperation seam."""

    requires_solution_rollback = False

    def __init__(self, node: Any, value: Any) -> None:
        self.node = node
        self.value = value

    def before(self) -> Any:
        return self.node.get_state()

    def apply(self) -> Any:
        return self.node.set_state(self.value)

    def readback(self) -> Any:
        return self.node.get_state()

    def requested(self) -> Any:
        return self.value

    def readback_matches(self, observed: Any) -> bool:
        return states_equal(observed, self.value)

    def receipt_detail(self) -> Mapping[str, Any]:
        return {}


def _as_int(value: Any) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else None


def _as_checkpoint_ref(value: Any) -> CheckpointRef | None:
    """Accept this module's checkpoint contract or a plain duck-typed stand-in."""
    if isinstance(value, CheckpointRef):
        return value
    if isinstance(value, Mapping):
        identity = value.get("identity") or value.get("path") or value.get("name")
        if not identity:
            return None
        return CheckpointRef(
            mode=str(value.get("mode") or "unknown"),
            name=str(value.get("name") or identity),
            identity=str(identity),
            journal_seq=_as_int(value.get("journal_seq")),
            include_data=(
                value.get("include_data")
                if isinstance(value.get("include_data"), bool)
                else None
            ),
            created_utc=str(value["created_utc"]) if value.get("created_utc") else None,
            restores_solution=(
                value.get("restores_solution")
                if isinstance(value.get("restores_solution"), bool)
                else None
            ),
            restores_mesh=(
                value.get("restores_mesh")
                if isinstance(value.get("restores_mesh"), bool)
                else None
            ),
            disclosure=(
                str(value["disclosure"]) if value.get("disclosure") else None
            ),
            detail={
                key: item
                for key, item in value.items()
                if key not in {"mode", "name", "identity", "path"}
            },
        )
    identity = (
        getattr(value, "identity", None)
        or getattr(value, "path", None)
        or getattr(value, "name", None)
    )
    if not identity:
        return None
    return CheckpointRef(
        mode=str(getattr(value, "mode", None) or "unknown"),
        name=str(getattr(value, "name", None) or identity),
        identity=str(identity),
        journal_seq=_as_int(getattr(value, "journal_seq", None)),
        include_data=(
            getattr(value, "include_data", None)
            if isinstance(getattr(value, "include_data", None), bool)
            else None
        ),
        created_utc=(
            str(getattr(value, "created_utc"))
            if getattr(value, "created_utc", None)
            else None
        ),
        restores_solution=(
            getattr(value, "restores_solution", None)
            if isinstance(getattr(value, "restores_solution", None), bool)
            else None
        ),
        restores_mesh=(
            getattr(value, "restores_mesh", None)
            if isinstance(getattr(value, "restores_mesh", None), bool)
            else None
        ),
        disclosure=(
            str(getattr(value, "disclosure"))
            if getattr(value, "disclosure", None)
            else None
        ),
        detail=_checkpoint_detail(value),
    )


def _as_rollback_proof(value: Any, checkpoint: CheckpointRef) -> RollbackProof | None:
    """Accept this module's rollback contract or a plain duck-typed stand-in."""
    if isinstance(value, RollbackProof):
        return value
    if value is None:
        return RollbackProof(
            attempted=True,
            restored=True,
            identity=checkpoint.identity,
            mode=checkpoint.mode,
            restored_utc=_utc_now(),
            detail={"proof": "adapter returned without raising"},
        )
    if isinstance(value, Mapping):
        restored = value.get("restored")
        if restored is None and isinstance(value.get("ok"), bool):
            restored = value.get("ok")
        return RollbackProof(
            attempted=True,
            restored=restored if isinstance(restored, bool) else True,
            identity=str(value.get("identity") or checkpoint.identity),
            mode=str(value.get("mode") or checkpoint.mode),
            restored_utc=(
                str(value["restored_utc"]) if value.get("restored_utc") else _utc_now()
            ),
            error=str(value["error"]) if value.get("error") else None,
            detail={
                key: item
                for key, item in value.items()
                if key not in {"identity", "mode", "restored", "restored_utc", "error"}
            },
        )
    restored = getattr(value, "restored", None)
    return RollbackProof(
        attempted=True,
        restored=restored if isinstance(restored, bool) else True,
        identity=str(getattr(value, "identity", None) or checkpoint.identity),
        mode=str(getattr(value, "mode", None) or checkpoint.mode),
        restored_utc=_utc_now(),
        error=(
            str(getattr(value, "error"))
            if getattr(value, "error", None)
            else None
        ),
        detail=_checkpoint_detail(value),
    )


def _checkpoint_detail(checkpoint: Any) -> dict[str, Any]:
    to_dict = getattr(checkpoint, "to_dict", None)
    if not callable(to_dict):
        return {}
    try:
        detail = to_dict()
    except Exception:
        return {}
    return dict(detail) if isinstance(detail, dict) else {}


class ResilientCheckpointAdapter:
    """Adapter over a PyFluent resilient session's checkpoint/rollback pair."""

    mode = "resilient-checkpoint"
    restores_solution = True
    restores_mesh = True

    def __init__(self, resilient: Any, *, name_prefix: str = "approved-txn") -> None:
        self._resilient = resilient
        self._prefix = str(name_prefix)

    def arm(self, *, transaction_id: str) -> CheckpointRef:
        name = f"{self._prefix}-{str(transaction_id)[:16]}"
        checkpoint = self._resilient.checkpoint(name)
        checkpoint_name = str(getattr(checkpoint, "name", "") or name)
        identity = str(getattr(checkpoint, "path", "") or checkpoint_name)
        journal_seq = getattr(checkpoint, "journal_seq", None)
        include_data = getattr(checkpoint, "include_data", None)
        return CheckpointRef(
            mode=self.mode,
            name=checkpoint_name,
            identity=identity,
            journal_seq=(
                int(journal_seq)
                if isinstance(journal_seq, int) and not isinstance(journal_seq, bool)
                else None
            ),
            include_data=include_data if isinstance(include_data, bool) else None,
            created_utc=_epoch_utc(getattr(checkpoint, "created_at", None)),
            restores_solution=True,
            restores_mesh=True,
            detail=_checkpoint_detail(checkpoint),
        )

    def rollback(self, checkpoint: CheckpointRef) -> RollbackProof:
        restored = self._resilient.rollback(checkpoint.name)
        restored_name = str(getattr(restored, "name", None) or "")
        restored_identity = str(getattr(restored, "path", None) or "")
        name_matches = not restored_name or restored_name == checkpoint.name
        identity_matches = (
            not restored_identity or restored_identity == checkpoint.identity
        )
        matched = name_matches and identity_matches
        return RollbackProof(
            attempted=True,
            restored=matched,
            identity=restored_identity or checkpoint.identity,
            mode=checkpoint.mode,
            restored_utc=_utc_now(),
            error=(
                None
                if matched
                else (
                    "resilient session restored "
                    f"name={restored_name or '<unspecified>'!r} "
                    f"path={restored_identity or '<unspecified>'!r}"
                )
            ),
            detail=_checkpoint_detail(restored),
        )


def checkpoint_adapter_for(solver: Any) -> CheckpointAdapter | None:
    """Return a resilient-checkpoint adapter when the solver advertises one."""
    if solver is None:
        return None
    try:
        resilient = getattr(solver, "resilient", None)
    except Exception:
        return None
    if resilient is None:
        return None
    if not callable(getattr(resilient, "checkpoint", None)):
        return None
    if not callable(getattr(resilient, "rollback", None)):
        return None
    return ResilientCheckpointAdapter(resilient)


def _payload_error(payload: Any) -> str:
    if isinstance(payload, Mapping):
        for key in ("message", "error", "error_code"):
            if payload.get(key):
                return str(payload[key])
    return ""


def _checkpoint_from_payload(payload: Any, *, mode: str) -> CheckpointRef | None:
    """Project a backend ``resilient_control(checkpoint)`` payload."""
    if not isinstance(payload, Mapping) or str(payload.get("status", "")).lower() != "ok":
        return None
    raw = payload.get("checkpoint")
    if raw is None:
        raw = payload
    if isinstance(raw, str) and raw.strip():
        include_data = payload.get("include_data")
        return CheckpointRef(
            mode=mode,
            name=raw,
            identity=raw,
            include_data=include_data if isinstance(include_data, bool) else None,
            restores_solution=True,
            restores_mesh=True,
            detail={"response": _jsonable(payload)},
        )
    checkpoint = _as_checkpoint_ref(raw)
    if checkpoint is None or not checkpoint.identity:
        return None
    include_data = checkpoint.include_data
    if include_data is None and isinstance(payload.get("include_data"), bool):
        include_data = payload["include_data"]
    return replace(
        checkpoint,
        mode=mode,
        include_data=include_data,
        restores_solution=True,
        restores_mesh=True,
        detail={**_checkpoint_detail(raw), "response": _jsonable(payload)},
    )


def _rollback_proof_from_payload(payload: Any, checkpoint: CheckpointRef) -> RollbackProof:
    """Project a backend ``resilient_control(rollback)`` payload, strictly."""
    status_ok = isinstance(payload, Mapping) and str(
        payload.get("status", "")
    ).lower() == "ok"
    restored_flag = payload.get("restored") if isinstance(payload, Mapping) else None
    restored = status_ok and (restored_flag if isinstance(restored_flag, bool) else True)
    error = None if status_ok else (_payload_error(payload) or "rollback did not report status ok")
    raw = payload.get("checkpoint") if isinstance(payload, Mapping) else None
    if status_ok and raw is not None and restored:
        if isinstance(raw, str):
            restored_name, restored_identity = raw, raw
        else:
            projected = _as_checkpoint_ref(raw)
            restored_name = projected.name if projected is not None else ""
            restored_identity = projected.identity if projected is not None else ""
        name_matches = not restored_name or restored_name == checkpoint.name
        identity_matches = not restored_identity or restored_identity == checkpoint.identity
        if not (name_matches and identity_matches):
            restored = False
            error = (
                "resilient session restored "
                f"name={restored_name or '<unspecified>'!r} "
                f"path={restored_identity or '<unspecified>'!r}"
            )
    return RollbackProof(
        attempted=True,
        restored=restored,
        identity=checkpoint.identity,
        mode=checkpoint.mode,
        restored_utc=_utc_now(),
        error=error,
        detail={"response": _jsonable(payload)},
    )


class AsyncResilientCheckpointAdapter:
    """Checkpoint/rollback over an async backend ``resilient_control``."""

    mode = "resilient-checkpoint"
    restores_solution = True
    restores_mesh = True
    disclosure = None

    def __init__(self, resilient_control: Callable[..., Any], *, name_prefix: str = "approved-txn"):
        self._control = resilient_control
        self._prefix = str(name_prefix)

    async def arm(self, *, transaction_id: str) -> CheckpointRef:
        name = f"{self._prefix}-{str(transaction_id)[:16]}"
        payload = await _maybe_await(self._control(action="checkpoint", name=name))
        checkpoint = _checkpoint_from_payload(payload, mode=self.mode)
        if checkpoint is None:
            raise RuntimeError(
                _payload_error(payload) or "resilient checkpoint returned no checkpoint identity"
            )
        return replace(checkpoint, armed_utc=_utc_now())

    async def rollback(self, checkpoint: CheckpointRef) -> RollbackProof:
        payload = await _maybe_await(self._control(action="rollback", name=checkpoint.name))
        return _rollback_proof_from_payload(payload, checkpoint)


class CaseSnapshotCheckpointAdapter:
    """Setup/settings-only checkpoint over ``capture_snapshot``/``apply_snapshot``.

    A snapshot never restores the mesh or ``.dat.h5`` solution fields, so this
    adapter declares that limitation and the lifecycle refuses solution writes
    that would depend on a snapshot-only rollback.
    """

    mode = "case-snapshot"
    restores_solution = False
    restores_mesh = False
    disclosure = SNAPSHOT_ROLLBACK_DISCLOSURE

    def __init__(
        self,
        capture_snapshot: Callable[..., Any],
        apply_snapshot: Callable[..., Any],
        checkpoint_dir: str | Path,
        *,
        name_prefix: str = "approved-txn",
    ) -> None:
        self._capture = capture_snapshot
        self._apply = apply_snapshot
        self._dir = Path(checkpoint_dir).expanduser().resolve()
        self._prefix = str(name_prefix)

    async def arm(self, *, transaction_id: str) -> CheckpointRef:
        self._dir.mkdir(parents=True, exist_ok=True)
        out_file = self._dir / f"{self._prefix}-{str(transaction_id)[:16]}.cas.h5"
        payload = await _maybe_await(
            self._capture(out_file=str(out_file), overwrite=True)
        )
        status_ok = isinstance(payload, Mapping) and str(
            payload.get("status", "")
        ).lower() == "ok"
        if not status_ok:
            raise RuntimeError(
                _payload_error(payload) or "CaseSnapshot capture did not report status ok"
            )
        identity = str(payload.get("out_file") or out_file)
        if not Path(identity).expanduser().is_file():
            raise RuntimeError(
                "CaseSnapshot capture reported status ok but wrote no snapshot file"
            )
        return CheckpointRef(
            mode=self.mode,
            name=Path(identity).name,
            identity=identity,
            include_data=False,
            created_utc=_utc_now(),
            restores_solution=False,
            restores_mesh=False,
            disclosure=self.disclosure,
            detail={
                "sha256": payload.get("sha256"),
                "size": payload.get("size"),
                "include_mesh": False,
                "include_data": False,
                "disclosure": self.disclosure,
            },
        )

    async def rollback(self, checkpoint: CheckpointRef) -> RollbackProof:
        try:
            payload = await _maybe_await(
                self._apply(case_file=checkpoint.identity, include_mesh=False)
            )
        except Exception as exc:  # noqa: BLE001 - a failed restore is evidence
            return RollbackProof(
                attempted=True,
                restored=False,
                identity=checkpoint.identity,
                mode=checkpoint.mode,
                restored_utc=_utc_now(),
                error=f"{type(exc).__name__}: {exc}",
                detail={
                    "restores_solution": False,
                    "restores_mesh": False,
                    "data_restored": False,
                    "mesh_restored": False,
                    "disclosure": self.disclosure,
                },
            )
        restored = isinstance(payload, Mapping) and str(
            payload.get("status", "")
        ).lower() == "ok"
        return RollbackProof(
            attempted=True,
            restored=restored,
            identity=checkpoint.identity,
            mode=checkpoint.mode,
            restored_utc=_utc_now(),
            error=None if restored else (_payload_error(payload) or "CaseSnapshot apply failed"),
            detail={
                "restores_solution": False,
                "restores_mesh": False,
                "data_restored": False,
                "mesh_restored": False,
                "disclosure": self.disclosure,
                "response": _jsonable(payload),
            },
        )


class FallbackCheckpointAdapter:
    """Prefer resilient rollback, fall back to a disclosed setup snapshot."""

    mode = "resilient-with-snapshot-fallback"
    restores_solution = False
    restores_mesh = False

    def __init__(self, preferred: Any, fallback: CaseSnapshotCheckpointAdapter) -> None:
        self._preferred = preferred
        self._fallback = fallback
        self._armed_with = "preferred"
        self.disclosure = fallback.disclosure

    async def arm(self, *, transaction_id: str) -> CheckpointRef:
        try:
            checkpoint = await _maybe_await(
                self._preferred.arm(transaction_id=transaction_id)
            )
        except Exception:  # noqa: BLE001 - snapshot is the declared fallback
            self._armed_with = "fallback"
            return await _maybe_await(
                self._fallback.arm(transaction_id=transaction_id)
            )
        self._armed_with = "preferred"
        return checkpoint

    async def rollback(self, checkpoint: CheckpointRef) -> RollbackProof:
        adapter = (
            self._fallback
            if self._armed_with == "fallback" or checkpoint.mode == self._fallback.mode
            else self._preferred
        )
        return await _maybe_await(adapter.rollback(checkpoint))


class ApprovedTransactionError(RuntimeError):
    """Base error for a transaction that did not produce an applied write."""

    failure_kind = "transaction"

    def __init__(
        self,
        message: str,
        *,
        transaction_id: str | None = None,
        target: str | None = None,
        step_id: str | None = None,
        capability: str | None = None,
        missing_evidence: list[str] | None = None,
        recovery_route: str = "stop",
        receipt: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.transaction_id = transaction_id
        self.target = target
        self.step_id = step_id
        self.capability = capability
        self.missing_evidence = list(missing_evidence or [])
        self.recovery_route = recovery_route
        self.receipt = dict(receipt) if receipt is not None else None


class TransactionBlocked(ApprovedTransactionError):
    """Raised when a precondition stops the transaction before any write."""

    failure_kind = "blocked"

    def __init__(
        self,
        message: str,
        *,
        blockers: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)
        self.blockers = list(blockers or [])


class TransactionConflict(TransactionBlocked):
    """Raised when an idempotency key is reused for a different transaction."""

    failure_kind = "idempotency-conflict"

    def __init__(
        self,
        message: str,
        *,
        conflicts: Mapping[str, Any],
        blockers: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        self.conflicts = dict(conflicts)
        super().__init__(message, blockers=list(blockers or []), **kwargs)


class TransactionRevisionConflict(TransactionBlocked):
    """Raised when a caller submits a write against a stale run revision."""

    failure_kind = "revision-conflict"

    def __init__(
        self,
        message: str,
        *,
        expected_revision: int,
        current_revision: int,
        **kwargs: Any,
    ) -> None:
        self.expected_revision = int(expected_revision)
        self.current_revision = int(current_revision)
        super().__init__(
            message,
            blockers=[f"revision: expected {self.expected_revision}, current {self.current_revision}"],
            **kwargs,
        )


class TransactionFailed(ApprovedTransactionError):
    """Raised when a write or its readback failed; rollback proof is attached."""

    def __init__(
        self,
        message: str,
        *,
        failure_kind: str,
        original_error: BaseException | None = None,
        rollback: Mapping[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(message, **kwargs)
        self.failure_kind = failure_kind
        self.original_error = original_error
        self.rollback = dict(rollback) if rollback is not None else None


class TransactionContention(ApprovedTransactionError):
    """Raised when another Approved Transaction already owns this run."""

    failure_kind = "contention"


@dataclass(frozen=True)
class TransactionResult:
    """Outcome of one applied or replayed Approved Transaction."""

    transaction_id: str
    idempotency_key: str
    target: str
    step_id: str
    capability: str
    before: Any
    after: Any
    checkpoint: Mapping[str, Any] | None
    receipt: Mapping[str, Any]
    receipt_path: str | None
    verdict: str = EVIDENCE_COMPLETE
    duplicate: bool = False
    detail: Mapping[str, Any] = field(default_factory=dict)


_RUN_TRANSACTION_LOCKS: dict[str, threading.Lock] = {}
_RUN_TRANSACTION_LOCKS_GUARD = threading.Lock()

try:  # pragma: no cover - platform-specific import
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None
try:  # pragma: no cover - platform-specific import
    import msvcrt as _msvcrt
except ImportError:  # pragma: no cover - POSIX
    _msvcrt = None


def _transaction_lock_handle(run_dir: Path) -> Any:
    evidence = run_dir / ".evidence"
    if not evidence.is_dir():
        return None
    handle = (evidence / ".transaction.lock").open("a+b")
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()
        os.fsync(handle.fileno())
    handle.seek(0)
    return handle


def _try_lock_handle(handle: Any) -> None:
    if _msvcrt is not None:
        _msvcrt.locking(handle.fileno(), _msvcrt.LK_NBLCK, 1)
    elif _fcntl is not None:
        _fcntl.flock(handle.fileno(), _fcntl.LOCK_EX | _fcntl.LOCK_NB)


def _unlock_handle(handle: Any) -> None:
    handle.seek(0)
    if _msvcrt is not None:
        _msvcrt.locking(handle.fileno(), _msvcrt.LK_UNLCK, 1)
    elif _fcntl is not None:
        _fcntl.flock(handle.fileno(), _fcntl.LOCK_UN)


@contextmanager
def transaction_lock(run_dir: str | Path) -> Iterator[None]:
    """Own the run's write slot, or raise contention rather than queueing.

    The process-wide lock catches threads; the run-owned lock file catches
    separate processes. A second caller is refused before it can inspect or
    mutate solver state, so two transactions can never interleave writes.
    """
    resolved = Path(run_dir).expanduser().resolve()
    key = str(resolved)
    with _RUN_TRANSACTION_LOCKS_GUARD:
        lock = _RUN_TRANSACTION_LOCKS.setdefault(key, threading.Lock())
    if not lock.acquire(blocking=False):
        raise TransactionContention(
            f"another Approved Transaction is already in flight for {resolved}",
            recovery_route="retry-readonly",
        )
    handle: Any = None
    locked = False
    try:
        try:
            handle = _transaction_lock_handle(resolved)
            if handle is not None:
                _try_lock_handle(handle)
                locked = True
        except (OSError, IOError) as exc:
            raise TransactionContention(
                f"another Approved Transaction holds {resolved / '.evidence' / '.transaction.lock'}: {exc}",
                recovery_route="retry-readonly",
            ) from exc
        yield
    finally:
        if handle is not None:
            try:
                if locked:
                    _unlock_handle(handle)
            finally:
                handle.close()
        lock.release()


class ApprovedTransaction:
    """One run-bound Approved Transaction around a single Fluent Write."""

    def __init__(
        self,
        run_dir: str | Path,
        *,
        step_id: str,
        capability: str,
        checkpoint_adapter: CheckpointAdapter | None,
        store: RunArtifactStore | None = None,
        event_sink: Callable[[dict[str, Any]], None] | None = None,
        transaction_id: str | None = None,
        policy_mode: str = "strict",
        expected_revision: int | None = None,
    ) -> None:
        self.run_dir = resolve_run_dir(run_dir)
        self.step_id = str(step_id)
        self.capability = str(capability)
        self.checkpoint_adapter = checkpoint_adapter
        self._store = store or RunArtifactStore(self.run_dir)
        self._event_sink = event_sink
        self.transaction_id = transaction_id
        self.policy_mode = str(policy_mode or "strict").strip().lower()
        self.expected_revision = expected_revision

    # -- public seam -----------------------------------------------------
    def execute(
        self,
        node: Any,
        value: Any,
        *,
        target: str,
        reason: str,
        idempotency_key: str | None = None,
    ) -> TransactionResult:
        """Apply one synchronous settings Fluent Write through the lifecycle.

        The canonical lifecycle is :meth:`execute_async`; this synchronous
        seam wraps a settings node in :class:`_SettingWrite` so both callers
        share exactly one set of gates.
        """
        return _run_coroutine_sync(
            self.execute_async(
                _SettingWrite(node, value),
                target=target,
                reason=reason,
                idempotency_key=idempotency_key,
            )
        )

    async def execute_async(
        self,
        operation: Any,
        *,
        target: str,
        reason: str,
        idempotency_key: str | None = None,
    ) -> TransactionResult:
        """Apply one Fluent Write through the approved lifecycle.

        ``operation`` may be any :class:`WriteOperation`; every backend method
        it calls is awaited through :func:`_maybe_await`. A repeated
        ``idempotency_key`` returns the persisted result without touching the
        solver. Contention raises before any state is read for mutation, and a
        blocked or failed transaction never reports success.
        """
        target = str(target)
        key = str(idempotency_key) if idempotency_key not in (None, "") else uuid4().hex
        receipt_id = transaction_receipt_id(key)
        transaction_id = self.transaction_id or uuid4().hex
        with transaction_lock(self.run_dir):
            existing = self._existing_receipt(receipt_id, key, target=target)
            if existing is not None:
                return self._replay(existing, key, target, transaction_id)
            return await self._apply_async(
                operation,
                target=target,
                reason=str(reason),
                key=key,
                receipt_id=receipt_id,
                transaction_id=transaction_id,
            )

    async def _apply_async(
        self,
        operation: Any,
        *,
        target: str,
        reason: str,
        key: str,
        receipt_id: str,
        transaction_id: str,
    ) -> TransactionResult:
        run_doc = self._load_run()
        if self._store.layout.legacy:
            return self._block(
                ["legacy runs are read-only: Approved Transactions need the .evidence store"],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                recovery_route="stop",
                missing_evidence=[".evidence"],
            )
        current_revision = int(run_doc.get("transaction_revision", 0) or 0)
        if self.expected_revision is not None and current_revision != int(self.expected_revision):
            raise TransactionRevisionConflict(
                f"run revision is {current_revision}, but the request expected {self.expected_revision}",
                expected_revision=int(self.expected_revision),
                current_revision=current_revision,
                target=target,
                step_id=self.step_id,
                capability=self.capability,
                transaction_id=transaction_id,
            )

        try:
            grant = self._authorize(run_doc)
        except StepRequirementError as exc:
            return self._block(
                [str(exc)],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                step_id=exc.step_id,
                recovery_route=exc.recovery_route,
                missing_evidence=exc.missing_evidence,
            )
        except PermissionError as exc:
            return self._block(
                [str(exc)],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                recovery_route="request-human",
                missing_evidence=["authorization.grant"],
            )

        validate = getattr(operation, "validate", None)
        if callable(validate):
            try:
                validation = _as_validation_outcome(await _maybe_await(validate()))
            except Exception as exc:  # noqa: BLE001 - validation failure blocks the write
                return self._block(
                    [
                        "static validation raised before any checkpoint or write: "
                        f"{type(exc).__name__}: {exc}"
                    ],
                    target=target,
                    reason=reason,
                    key=key,
                    transaction_id=transaction_id,
                    run_doc=run_doc,
                    grant=grant,
                    recovery_route="fix-arguments",
                    missing_evidence=["validation"],
                    transaction_status="aborted_validation",
                    detail={"validation": {"error": f"{type(exc).__name__}: {exc}"}},
                )
            if validation is not None and not bool(getattr(validation, "valid", True)):
                return self._block(
                    [
                        str(
                            getattr(validation, "error", None)
                            or "write validation failed before any checkpoint or solver write"
                        )
                    ],
                    target=target,
                    reason=reason,
                    key=key,
                    transaction_id=transaction_id,
                    run_doc=run_doc,
                    grant=grant,
                    recovery_route="fix-arguments",
                    missing_evidence=["validation"],
                    transaction_status="aborted_validation",
                    detail={
                        "validation": dict(getattr(validation, "detail", {}) or {})
                    },
                )

        try:
            requested = await _maybe_await(operation.requested())
        except Exception as exc:  # noqa: BLE001 - unreadable request blocks the write
            return self._block(
                [
                    "requested-value description failed before any checkpoint or write: "
                    f"{type(exc).__name__}: {exc}"
                ],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                recovery_route="fix-arguments",
                missing_evidence=["requested-value"],
            )

        adapter = self.checkpoint_adapter
        if adapter is None:
            return self._block(
                ["no checkpoint capability: the solver session has no resilient checkpoint/rollback"],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                recovery_route="stop",
                missing_evidence=["checkpoint"],
            )

        requires_solution = bool(getattr(operation, "requires_solution_rollback", False))
        if requires_solution and not _adapter_restores_solution(adapter):
            disclosure = _adapter_disclosure(adapter) or SNAPSHOT_ROLLBACK_DISCLOSURE
            return self._block(
                [
                    "snapshot-only rollback is incompatible with a write that changes solution data",
                    disclosure,
                ],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                recovery_route="fix-arguments",
                missing_evidence=["checkpoint", "solution-data"],
                detail={"snapshot_disclosure": disclosure},
            )

        try:
            before = await _maybe_await(operation.before())
        except Exception as exc:  # noqa: BLE001 - any readback failure blocks the write
            return self._block(
                [f"before-state readback failed before any write: {type(exc).__name__}: {exc}"],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                recovery_route="retry-readonly",
                missing_evidence=["before-state"],
            )

        try:
            armed = await _maybe_await(adapter.arm(transaction_id=transaction_id))
        except Exception as exc:  # noqa: BLE001 - an unarmed checkpoint blocks the write
            return self._block(
                [f"checkpoint could not be armed: {type(exc).__name__}: {exc}"],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                recovery_route="stop",
                missing_evidence=["checkpoint"],
            )
        checkpoint = _as_checkpoint_ref(armed)
        if checkpoint is not None and checkpoint.identity:
            checkpoint = replace(
                checkpoint,
                armed_utc=_utc_now(),
                restores_solution=(
                    checkpoint.restores_solution
                    if checkpoint.restores_solution is not None
                    else _adapter_restores_solution(adapter)
                ),
                restores_mesh=(
                    checkpoint.restores_mesh
                    if checkpoint.restores_mesh is not None
                    else bool(getattr(adapter, "restores_mesh", True))
                ),
                disclosure=checkpoint.disclosure or _adapter_disclosure(adapter),
            )
        if checkpoint is None or not checkpoint.identity:
            return self._block(
                ["checkpoint adapter returned no checkpoint identity"],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                recovery_route="stop",
                missing_evidence=["checkpoint"],
            )

        if requires_solution and (
            checkpoint.restores_solution is False
            or checkpoint.include_data is False
        ):
            disclosure = checkpoint.disclosure or SNAPSHOT_ROLLBACK_DISCLOSURE
            return self._block(
                [
                    "armed checkpoint cannot restore solution data",
                    disclosure,
                ],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                checkpoint=checkpoint,
                recovery_route="fix-arguments",
                missing_evidence=["checkpoint", "solution-data"],
                detail={"snapshot_disclosure": disclosure},
            )

        # The grant may have been revoked while the checkpoint was written.
        try:
            grant = self._require_active_grant(run_doc)
        except PermissionError as exc:
            return self._block(
                [f"permission grant no longer authorizes {self.capability}: {exc}"],
                target=target,
                reason=reason,
                key=key,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                checkpoint=checkpoint,
                recovery_route="request-human",
                missing_evidence=["authorization.grant"],
            )

        try:
            await _maybe_await(operation.apply())
        except Exception as exc:
            rollback = await self._rollback_async(
                operation, before, checkpoint, target=target
            )
            return self._fail(
                f"write error: {type(exc).__name__}: {exc}",
                failure_kind="write-error",
                original_error=exc,
                target=target,
                reason=reason,
                key=key,
                receipt_id=receipt_id,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                after=None,
                requested=requested,
                readback_matches=None,
                checkpoint=checkpoint,
                rollback=rollback,
                detail=await self._operation_detail(operation),
            )

        try:
            after = await _maybe_await(operation.readback())
        except Exception as exc:
            rollback = await self._rollback_async(
                operation, before, checkpoint, target=target
            )
            return self._fail(
                f"readback failed after the write: {type(exc).__name__}: {exc}",
                failure_kind="readback-error",
                original_error=exc,
                target=target,
                reason=reason,
                key=key,
                receipt_id=receipt_id,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                after=None,
                requested=requested,
                readback_matches=False,
                checkpoint=checkpoint,
                rollback=rollback,
                detail=await self._operation_detail(operation),
            )

        try:
            readback_matches = bool(
                await _maybe_await(operation.readback_matches(after))
            )
        except Exception as exc:
            rollback = await self._rollback_async(
                operation, before, checkpoint, target=target
            )
            return self._fail(
                f"readback comparison failed after the write: {type(exc).__name__}: {exc}",
                failure_kind="readback-error",
                original_error=exc,
                target=target,
                reason=reason,
                key=key,
                receipt_id=receipt_id,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                after=after,
                requested=requested,
                readback_matches=None,
                checkpoint=checkpoint,
                rollback=rollback,
                detail=await self._operation_detail(operation),
            )

        if not readback_matches:
            rollback = await self._rollback_async(
                operation, before, checkpoint, target=target
            )
            return self._fail(
                f"readback mismatch: observed {_jsonable(after)!r} "
                f"for requested {_jsonable(requested)!r}",
                failure_kind="readback-mismatch",
                target=target,
                reason=reason,
                key=key,
                receipt_id=receipt_id,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                after=after,
                requested=requested,
                readback_matches=False,
                checkpoint=checkpoint,
                rollback=rollback,
                detail=await self._operation_detail(operation),
            )

        verify = getattr(operation, "verify", None)
        if callable(verify):
            try:
                verification = await _maybe_await(verify())
            except Exception as exc:  # noqa: BLE001 - probe failure is unproven health
                verification = VerificationOutcome(
                    performed=True,
                    healthy=False,
                    reason=f"verification probe raised {type(exc).__name__}: {exc}",
                    detail={"error": f"{type(exc).__name__}: {exc}"},
                )
            if verification is not None and not isinstance(
                verification, VerificationOutcome
            ):
                verification = VerificationOutcome(
                    performed=True,
                    healthy=False,
                    reason="verification returned an unsupported result",
                    detail={"result": repr(verification)},
                )
            if verification is not None and not bool(
                getattr(verification, "healthy", True)
            ):
                rollback = await self._rollback_async(
                    operation, before, checkpoint, target=target
                )
                return self._fail(
                    "verification failed: "
                    + str(getattr(verification, "reason", None) or "unhealthy telemetry"),
                    failure_kind="verification-failed",
                    target=target,
                    reason=reason,
                    key=key,
                    receipt_id=receipt_id,
                    transaction_id=transaction_id,
                    run_doc=run_doc,
                    grant=grant,
                    before=before,
                    after=after,
                    requested=requested,
                    readback_matches=True,
                    checkpoint=checkpoint,
                    rollback=rollback,
                    detail={
                        **await self._operation_detail(operation),
                        **dict(getattr(verification, "detail", {}) or {}),
                    },
                )

        # The grant must still authorize the run at the moment the write is committed.
        try:
            commit_grant = self._require_active_grant()
        except PermissionError as exc:
            rollback = await self._rollback_async(
                operation, before, checkpoint, target=target
            )
            return self._fail(
                f"permission grant was revoked before commit: {exc}",
                failure_kind="grant-revoked-before-commit",
                original_error=exc,
                target=target,
                reason=reason,
                key=key,
                receipt_id=receipt_id,
                transaction_id=transaction_id,
                run_doc=run_doc,
                grant=grant,
                before=before,
                after=after,
                requested=requested,
                readback_matches=True,
                checkpoint=checkpoint,
                rollback=rollback,
                detail=await self._operation_detail(operation),
            )
        grant = commit_grant

        detail = await self._operation_detail(operation)
        next_revision = current_revision + 1
        payload = self._receipt_payload(
            transaction_id=transaction_id,
            target=target,
            reason=reason,
            key=key,
            run_doc=run_doc,
            grant=grant,
            outcome="applied",
            verdict=EVIDENCE_COMPLETE,
            before=before,
            after=after,
            requested=requested,
            readback_matches=True,
            checkpoint=checkpoint,
            rollback={
                "attempted": False,
                "restored": None,
                "ok": False,
                "identity": checkpoint.identity,
                "mode": checkpoint.mode,
                "reason": "no rollback required",
            },
            error=None,
            extra=detail,
            revision=next_revision,
            previous_revision=current_revision,
        )
        revision_written = False
        try:
            self._write_run_revision(run_doc, next_revision)
            revision_written = True
            receipt, receipt_error = self._commit(payload, receipt_id=receipt_id)
        except Exception as exc:  # noqa: BLE001 - surfaced as a failed commit
            receipt, receipt_error = None, f"{type(exc).__name__}: {exc}"
        if receipt is None:
            if revision_written:
                try:
                    self._write_run_revision(run_doc, current_revision)
                except Exception as revert_exc:  # noqa: BLE001 - surface alongside receipt error
                    receipt_error = (
                        f"{receipt_error}; revision revert to {current_revision} failed: "
                        f"{type(revert_exc).__name__}: {revert_exc}"
                    )
            rollback = await self._rollback_async(
                operation, before, checkpoint, target=target
            )
            failure_payload = self._receipt_payload(
                transaction_id=transaction_id,
                target=target,
                reason=reason,
                key=key,
                run_doc=run_doc,
                grant=grant,
                outcome="failed",
                verdict=FAIL,
                before=before,
                after=after,
                requested=requested,
                readback_matches=True,
                checkpoint=checkpoint,
                rollback=rollback.to_dict() if isinstance(rollback, RollbackProof) else rollback,
                error=f"receipt commit failed: {receipt_error}",
                extra=detail,
            )
            failure_receipt, _ = self._commit(failure_payload, receipt_id=None)
            self._emit_set_event(
                target=target,
                status="failed",
                before=before,
                after=after,
                readback=after,
                checkpoint=checkpoint,
                reason=f"{reason}; receipt commit failed after rollback",
            )
            raise TransactionFailed(
                f"approved transaction could not persist its receipt after a successful write: {receipt_error}",
                failure_kind="receipt-commit-failed",
                target=target,
                step_id=self.step_id,
                capability=self.capability,
                transaction_id=transaction_id,
                recovery_route="stop",
                missing_evidence=["receipt"],
                receipt=failure_receipt,
                rollback=rollback.to_dict() if isinstance(rollback, RollbackProof) else rollback,
            )

        self._emit_set_event(
            target=target,
            status="success",
            before=before,
            after=after,
            readback=after,
            checkpoint=checkpoint,
            reason=reason,
        )
        return TransactionResult(
            transaction_id=transaction_id,
            idempotency_key=key,
            target=target,
            step_id=self.step_id,
            capability=self.capability,
            before=before,
            after=after,
            checkpoint=checkpoint.to_dict(),
            receipt=receipt,
            receipt_path=receipt.get("path"),
            verdict=EVIDENCE_COMPLETE,
            detail=detail,
        )

    async def _operation_detail(self, operation: Any) -> dict[str, Any]:
        getter = getattr(operation, "receipt_detail", None)
        if not callable(getter):
            return {}
        try:
            detail = await _maybe_await(getter())
        except Exception:  # noqa: BLE001 - detail must never mask a committed write
            return {}
        return dict(detail) if isinstance(detail, Mapping) else {}

    # -- authorization ---------------------------------------------------
    def _effective_policy_mode(self, run_doc: Mapping[str, Any] | None = None) -> str:
        """Never allow a standard-policy caller to downgrade a strict run."""
        if self.policy_mode == "strict":
            return "strict"
        if isinstance(run_doc, Mapping):
            run_policy = str(run_doc.get("policy_mode") or "strict").strip().lower()
            if run_policy != "standard":
                return "strict"
        return self.policy_mode

    def _standard_grant(self) -> dict[str, Any]:
        return {
            "grant_id": "standard-policy",
            "scope": "standard-policy",
            "grantor": "policy:standard",
            "policy_mode": "standard",
        }

    def _require_active_grant(self, run_doc: Mapping[str, Any] | None = None) -> dict[str, Any]:
        if self._effective_policy_mode(run_doc) == "standard":
            return self._standard_grant()
        return require_grant(self.run_dir, self.capability)

    def _authorize(self, run_doc: Mapping[str, Any] | None = None) -> dict[str, Any]:
        """Require the Workflow Step and the Permission Grant for this capability."""
        if self._effective_policy_mode(run_doc) == "standard":
            return self._standard_grant()
        require_step(self.run_dir, self.step_id, capability=self.capability)
        return require_grant(self.run_dir, self.capability)

    def _load_run(self) -> dict[str, Any]:
        path = self._store.path_for("run.json")
        try:
            run_doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TransactionBlocked(
                f"run.json is unavailable: {type(exc).__name__}: {exc}",
                step_id=self.step_id,
                capability=self.capability,
                missing_evidence=["run.json"],
                recovery_route="return-L0",
            ) from exc
        if not isinstance(run_doc, dict):
            raise TransactionBlocked(
                "run.json must contain an object",
                step_id=self.step_id,
                capability=self.capability,
                missing_evidence=["run.json"],
                recovery_route="return-L0",
            )
        return run_doc

    # -- receipts --------------------------------------------------------
    def _receipt_path(self, receipt_id: str) -> Path:
        """Resolve a receipt through the manifest so version changes keep idempotency."""
        if not self._store.layout.legacy:
            try:
                artifacts = self._store.layout.load_manifest().get("artifacts")
            except ValueError as exc:
                raise TransactionBlocked(
                    f"manifest is unreadable while resolving receipt {receipt_id!r}: {exc}",
                    step_id=self.step_id,
                    capability=self.capability,
                    missing_evidence=["manifest.json"],
                    recovery_route="stop",
                ) from exc
            entry = artifacts.get(receipt_id) if isinstance(artifacts, dict) else None
            rel = entry.get("path") if isinstance(entry, dict) else None
            if isinstance(rel, str) and rel:
                target = (self.run_dir / rel).resolve()
                try:
                    target.relative_to(self.run_dir)
                except ValueError as exc:
                    raise TransactionBlocked(
                        f"manifest receipt {receipt_id!r} escapes the run directory",
                        step_id=self.step_id,
                        capability=self.capability,
                        missing_evidence=[f"raw/{receipt_id}.json"],
                        recovery_route="stop",
                    ) from exc
                return target
        return self._store.path_for(f"raw/{receipt_id}.json")

    def _existing_receipt(
        self, receipt_id: str, idempotency_key: str, *, target: str
    ) -> dict[str, Any] | None:
        path = self._receipt_path(receipt_id)
        if not path.is_file():
            if not self._store.layout.legacy:
                artifacts = self._store.layout.load_manifest().get("artifacts")
                if isinstance(artifacts, dict) and receipt_id in artifacts:
                    raise TransactionBlocked(
                        f"manifest registers receipt {receipt_id!r} but its evidence file is missing",
                        step_id=self.step_id,
                        capability=self.capability,
                        missing_evidence=[f"raw/{receipt_id}.json"],
                        recovery_route="stop",
                    )
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise TransactionBlocked(
                f"existing transaction receipt {receipt_id!r} is unreadable: {exc}",
                step_id=self.step_id,
                capability=self.capability,
                missing_evidence=[f"raw/{receipt_id}.json"],
                recovery_route="stop",
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema") != RECEIPT_SCHEMA
            or payload.get("idempotency_key") != idempotency_key
        ):
            raise TransactionBlocked(
                f"receipt {receipt_id!r} is not the Approved Transaction receipt for this key",
                step_id=self.step_id,
                capability=self.capability,
                missing_evidence=[f"raw/{receipt_id}.json"],
                recovery_route="stop",
            )
        conflicts = self._scope_conflicts(payload, target)
        if conflicts:
            self._raise_conflict(payload, idempotency_key, target, conflicts)
        return payload

    def _scope_conflicts(
        self, payload: Mapping[str, Any], target: str
    ) -> dict[str, dict[str, Any]]:
        expected = {
            "target": target,
            "step": self.step_id,
            "capability": self.capability,
        }
        return {
            field: {"recorded": payload.get(field), "requested": requested}
            for field, requested in expected.items()
            if payload.get(field) != requested
        }

    def _raise_conflict(
        self,
        payload: Mapping[str, Any],
        idempotency_key: str,
        target: str,
        conflicts: Mapping[str, dict[str, Any]],
    ) -> NoReturn:
        raise TransactionConflict(
            f"idempotency key {idempotency_key!r} already belongs to a different "
            f"Approved Transaction: {', '.join(sorted(conflicts))}",
            conflicts=conflicts,
            blockers=[
                f"idempotency key {idempotency_key!r} recorded {field} "
                f"{conflicts[field]['recorded']!r}, not {conflicts[field]['requested']!r}"
                for field in sorted(conflicts)
            ],
            target=target,
            step_id=self.step_id,
            capability=self.capability,
            missing_evidence=["idempotency-key"],
            recovery_route="stop",
            receipt=payload,
        )

    def _replay(
        self,
        payload: Mapping[str, Any],
        key: str,
        target: str,
        transaction_id: str,
    ) -> TransactionResult:
        receipt_id = str(payload.get("receipt_id") or transaction_receipt_id(key))
        receipt_path = self._receipt_path(receipt_id).relative_to(self.run_dir).as_posix()
        conflicts = self._scope_conflicts(payload, target)
        if conflicts:
            self._raise_conflict(payload, key, target, conflicts)
        verdict = str(payload.get("verdict") or FAIL)
        if verdict != EVIDENCE_COMPLETE:
            raise TransactionFailed(
                f"idempotency key {key!r} already recorded a {verdict} transaction; it was not reapplied",
                failure_kind="replayed-" + str(payload.get("outcome") or "failure"),
                transaction_id=str(payload.get("transaction_id") or transaction_id),
                target=target,
                step_id=self.step_id,
                capability=self.capability,
                recovery_route="stop",
                receipt=payload,
                rollback=payload.get("rollback"),
            )
        replayed = dict(payload)
        replayed.setdefault("receipt_id", receipt_id)
        replayed.setdefault("path", receipt_path)
        return TransactionResult(
            transaction_id=str(payload.get("transaction_id") or transaction_id),
            idempotency_key=key,
            target=target,
            step_id=str(payload.get("step") or self.step_id),
            capability=str(payload.get("capability") or self.capability),
            before=payload.get("before"),
            after=payload.get("after"),
            checkpoint=payload.get("checkpoint"),
            receipt=replayed,
            receipt_path=receipt_path,
            verdict=verdict,
            duplicate=True,
            detail=dict(payload.get("write") or {}),
        )

    def _write_run_revision(self, run_doc: Mapping[str, Any], revision: int) -> None:
        # Reload latest run.json so long-running writes never clobber concurrent metadata updates.
        try:
            fresh = self._load_run()
        except TransactionBlocked:
            fresh = dict(run_doc)
        updated = dict(fresh)
        updated["transaction_revision"] = int(revision)
        self._store.write_json("run.json", updated)

    def _commit(
        self, payload: dict[str, Any], *, receipt_id: str | None
    ) -> tuple[dict[str, Any] | None, str | None]:
        try:
            receipt = self._store.commit_receipt(
                payload,
                tool=RECEIPT_TOOL,
                receipt_id=receipt_id,
                step=self.step_id,
                sources=("run.json",),
            )
        except Exception as exc:  # noqa: BLE001 - surfaced to the caller as evidence failure
            return None, f"{type(exc).__name__}: {exc}"
        committed = dict(payload)
        committed.update({key: value for key, value in receipt.items() if key not in committed})
        return committed, None

    def _receipt_payload(
        self,
        *,
        transaction_id: str,
        target: str,
        reason: str,
        key: str,
        run_doc: Mapping[str, Any],
        grant: Mapping[str, Any] | None,
        outcome: str,
        verdict: str,
        before: Any,
        after: Any,
        requested: Any,
        readback_matches: bool | None,
        checkpoint: CheckpointRef | None,
        rollback: Any,
        error: str | None,
        extra: Mapping[str, Any] | None = None,
        transaction_status: str | None = None,
        revision: int | None = None,
        previous_revision: int | None = None,
    ) -> dict[str, Any]:
        run_id = run_doc.get("run_id") if isinstance(run_doc, dict) else None
        run_identifier = run_id or self.run_dir.name
        grant_id = grant.get("grant_id") if isinstance(grant, Mapping) else None
        checkpoint_doc = (
            checkpoint.to_dict() if isinstance(checkpoint, CheckpointRef) else None
        )
        rollback_doc = (
            rollback.to_dict()
            if isinstance(rollback, RollbackProof)
            else dict(rollback or {"attempted": False, "restored": None})
        )
        rollback_doc.setdefault(
            "ok",
            bool(
                rollback_doc.get("attempted") is True
                and rollback_doc.get("restored") is True
            ),
        )
        if transaction_status is None:
            if outcome == "applied":
                transaction_status = "committed"
            elif outcome == "blocked":
                transaction_status = "blocked"
            else:
                transaction_status = (
                    "rolled_back" if rollback_doc.get("ok") is True else "failed"
                )
        payload: dict[str, Any] = {
            "schema": RECEIPT_SCHEMA,
            "kind": "approved_transaction",
            "producer": RECEIPT_TOOL,
            "tool": RECEIPT_TOOL,
            "run": {
                "run_id": run_identifier,
                "run_dir": self.run_dir.name,
                "contract_revision": run_doc.get("contract_revision"),
            },
            "run_id": run_identifier,
            "contract_revision": run_doc.get("contract_revision"),
            "revision": (
                int(run_doc.get("transaction_revision", 0) or 0)
                if revision is None
                else int(revision)
            ),
            "previous_revision": (
                int(run_doc.get("transaction_revision", 0) or 0)
                if previous_revision is None
                else int(previous_revision)
            ),
            "step": self.step_id,
            "capability": self.capability,
            "policy_mode": self._effective_policy_mode(run_doc),
            "grant_id": grant_id,
            "grant_scope": grant.get("scope") if isinstance(grant, Mapping) else None,
            "transaction_id": transaction_id,
            "idempotency_key": key,
            "target": target,
            "reason": reason,
            "outcome": outcome,
            "transaction_status": transaction_status,
            "verdict": verdict,
            "mechanical_verdict": verdict,
            "verdict_cap": EVIDENCE_COMPLETE,
            "checkpoint": checkpoint_doc,
            "before": _jsonable(before),
            "requested": _jsonable(requested),
            "after": _jsonable(after),
            "readback": {
                "observed": _jsonable(after),
                "matches": readback_matches,
            },
            "rollback": rollback_doc,
            "error": error,
            "observed_utc": _utc_now(),
        }
        if extra:
            write_detail = _jsonable(dict(extra))
            payload["write"] = write_detail
            for name in (
                "before_iteration",
                "after_iteration",
                "execution",
                "verification",
                "autopilot",
                "patch_sha256",
                "write_scope",
                "verification_probe",
            ):
                if name in write_detail:
                    payload[name] = write_detail[name]
        return payload

    # -- failure paths ---------------------------------------------------
    def _block(
        self,
        blockers: list[str],
        *,
        target: str,
        reason: str,
        key: str,
        transaction_id: str,
        run_doc: Mapping[str, Any],
        grant: Mapping[str, Any] | None = None,
        before: Any = None,
        checkpoint: CheckpointRef | None = None,
        step_id: str | None = None,
        missing_evidence: list[str] | None = None,
        recovery_route: str = "stop",
        transaction_status: str = "blocked",
        detail: Mapping[str, Any] | None = None,
    ) -> NoReturn:
        message = (
            f"approved transaction blocked before Fluent Write on {target}: "
            + "; ".join(blockers)
        )
        payload = self._receipt_payload(
            transaction_id=transaction_id,
            target=target,
            reason=reason,
            key=key,
            run_doc=run_doc,
            grant=grant,
            outcome="blocked",
            verdict=BLOCKED,
            before=before,
            after=None,
            requested=None,
            readback_matches=None,
            checkpoint=checkpoint,
            rollback={"attempted": False, "restored": None, "reason": "no write was attempted"},
            error="; ".join(blockers),
            extra=detail,
            transaction_status=transaction_status,
        )
        payload["blockers"] = list(blockers)
        receipt, receipt_error = self._commit(payload, receipt_id=None)
        detail_message = message if receipt_error is None else f"{message}; receipt not persisted: {receipt_error}"
        self._emit(
            {
                "phase": "execute",
                "action": "set_setting",
                "target": target,
                "status": "blocked",
                "mutating": False,
                "before": before,
                "after": None,
                "readback": None,
                "checkpoint": (
                    self._event_checkpoint(checkpoint) if checkpoint is not None else None
                ),
                "reason": "; ".join(blockers),
            }
        )
        raise TransactionBlocked(
            detail_message,
            blockers=blockers,
            transaction_id=transaction_id,
            target=target,
            step_id=step_id or self.step_id,
            capability=self.capability,
            missing_evidence=missing_evidence,
            recovery_route=recovery_route,
            receipt=receipt,
        )

    def _fail(
        self,
        failure: str,
        *,
        failure_kind: str,
        target: str,
        reason: str,
        key: str,
        receipt_id: str,
        transaction_id: str,
        run_doc: Mapping[str, Any],
        grant: Mapping[str, Any] | None,
        before: Any,
        after: Any,
        requested: Any,
        readback_matches: bool | None,
        checkpoint: CheckpointRef,
        rollback: RollbackProof | Mapping[str, Any],
        original_error: BaseException | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> NoReturn:
        rollback_doc = (
            rollback.to_dict()
            if isinstance(rollback, RollbackProof)
            else dict(rollback or {"attempted": False, "restored": None})
        )
        rollback_doc.setdefault(
            "ok",
            bool(
                rollback_doc.get("attempted") is True
                and rollback_doc.get("restored") is True
            ),
        )
        rollback_ok = rollback_doc.get("ok") is True
        message = f"approved transaction failed on {target}: {failure}"
        if not rollback_ok:
            message += (
                f"; rollback not proven: {rollback_doc.get('error') or 'checkpoint restore was not confirmed'}"
            )
        payload = self._receipt_payload(
            transaction_id=transaction_id,
            target=target,
            reason=reason,
            key=key,
            run_doc=run_doc,
            grant=grant,
            outcome="failed",
            verdict=FAIL,
            before=before,
            after=after,
            requested=requested,
            readback_matches=readback_matches,
            checkpoint=checkpoint,
            rollback=rollback_doc,
            error=failure,
            extra=detail,
        )
        receipt, receipt_error = self._commit(payload, receipt_id=receipt_id)
        if receipt_error is not None:
            message += f"; receipt not persisted: {receipt_error}"
        self._emit_set_event(
            target=target,
            status="failed",
            before=before,
            after=after,
            readback=after,
            checkpoint=checkpoint,
            reason=(
                f"{reason}; {failure}"
                if failure_kind == "readback-mismatch"
                else f"{reason}; {failure}; rollback={'restored' if rollback_ok else 'unproven'}"
            ),
        )
        raise TransactionFailed(
            message,
            failure_kind=failure_kind,
            original_error=original_error,
            target=target,
            step_id=self.step_id,
            capability=self.capability,
            transaction_id=transaction_id,
            recovery_route="escalate-human" if not rollback_ok else "rollback-checkpoint",
            missing_evidence=[] if rollback_ok else ["rollback-proof"],
            receipt=receipt,
            rollback=rollback_doc,
        )

    async def _rollback_async(
        self,
        operation: Any,
        before: Any,
        checkpoint: CheckpointRef,
        *,
        target: str,
    ) -> RollbackProof:
        if self.checkpoint_adapter is None:  # pragma: no cover - guarded before write
            return RollbackProof(
                attempted=False,
                restored=False,
                identity=checkpoint.identity,
                mode=checkpoint.mode,
                error="no checkpoint adapter is available",
            )
        try:
            raw_proof = await _maybe_await(
                self.checkpoint_adapter.rollback(checkpoint)
            )
        except Exception as exc:  # noqa: BLE001 - a failed restore is evidence, not a crash
            proof = RollbackProof(
                attempted=True,
                restored=False,
                identity=checkpoint.identity,
                mode=checkpoint.mode,
                restored_utc=_utc_now(),
                error=f"{type(exc).__name__}: {exc}",
            )
        else:
            proof = _as_rollback_proof(raw_proof, checkpoint)
            if proof is None:
                proof = RollbackProof(
                    attempted=True,
                    restored=False,
                    identity=checkpoint.identity,
                    mode=checkpoint.mode,
                    restored_utc=_utc_now(),
                    error=f"checkpoint adapter returned {type(raw_proof).__name__}, not a rollback proof",
                )
        try:
            observed = await _maybe_await(operation.readback())
        except Exception:
            observed = None
        proof = RollbackProof(
            attempted=proof.attempted,
            restored=proof.restored,
            identity=proof.identity,
            mode=proof.mode,
            restored_utc=proof.restored_utc,
            observed=observed,
            before_restored=(
                states_equal(observed, before) if observed is not None else None
            ),
            error=proof.error,
            detail=proof.detail,
        )
        self._emit(
            {
                "phase": "execute",
                "action": "rollback",
                "target": target,
                "status": "success" if proof.restored else "failed",
                "mutating": False,
                "before": before,
                "after": observed,
                "readback": observed,
                "checkpoint": self._event_checkpoint(checkpoint),
                "reason": (
                    f"restored checkpoint {checkpoint.name!r}"
                    if proof.restored
                    else f"checkpoint restore failed: {proof.error}"
                ),
            }
        )
        return proof

    # -- events ----------------------------------------------------------
    def _emit(self, event: dict[str, Any]) -> None:
        if self._event_sink is not None:
            self._event_sink(dict(event))

    def _event_checkpoint(self, checkpoint: CheckpointRef) -> str:
        """Return an event-safe checkpoint identity relative to the run."""
        try:
            return (
                Path(checkpoint.identity)
                .expanduser()
                .resolve()
                .relative_to(self.run_dir)
                .as_posix()
            )
        except (OSError, ValueError):
            return checkpoint.name or checkpoint.identity

    def _emit_set_event(
        self,
        *,
        target: str,
        status: str,
        before: Any,
        after: Any,
        readback: Any,
        checkpoint: CheckpointRef | None,
        reason: str,
    ) -> None:
        self._emit(
            {
                "phase": "execute",
                "action": "set_setting",
                "target": target,
                "status": status,
                "mutating": status in {"success", "failed"},
                "before": before,
                "after": after,
                "readback": readback,
                "checkpoint": (
                    self._event_checkpoint(checkpoint) if checkpoint is not None else None
                ),
                "reason": reason,
            }
        )


__all__ = [
    "ApprovedTransaction",
    "ApprovedTransactionError",
    "AsyncResilientCheckpointAdapter",
    "CaseSnapshotCheckpointAdapter",
    "CheckpointAdapter",
    "CheckpointRef",
    "FallbackCheckpointAdapter",
    "ResilientCheckpointAdapter",
    "RollbackProof",
    "SNAPSHOT_ROLLBACK_DISCLOSURE",
    "TransactionBlocked",
    "TransactionConflict",
    "TransactionContention",
    "TransactionFailed",
    "TransactionResult",
    "TransactionRevisionConflict",
    "ValidationOutcome",
    "VerificationOutcome",
    "WriteOperation",
    "checkpoint_adapter_for",
    "states_equal",
    "transaction_lock",
    "transaction_receipt_id",
]

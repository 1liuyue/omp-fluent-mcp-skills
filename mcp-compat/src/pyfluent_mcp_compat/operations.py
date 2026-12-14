"""Track session operations and their receipts without inspecting solver handles."""
from __future__ import annotations

import asyncio
import os
from contextvars import ContextVar
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .diagnostics import parse_solver_output
from .error_receipt import recovery_directive
from .error_receipt_typed import ReceiptError
from .receipts import fallback_directory, write_receipt


class OperationInProgressError(ReceiptError):
    """Raised when a solver call would wait behind a call that is already running."""

    error_code = "operation_in_progress"
    error_class = "busy"
    recovery = recovery_directive(
        "wait",
        hint="call session_status and wait until state=finished; do not retry yet",
    )


class _OperationLock:
    """Fail fast instead of queueing behind the operation that already holds the lock."""

    def __init__(self, inner: asyncio.Lock, lifecycle: SessionLifecycle) -> None:
        self._inner = inner
        self._lifecycle = lifecycle

    async def __aenter__(self) -> None:
        self._lifecycle.refuse_if_busy()
        return await self._inner.__aenter__()

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        return await self._inner.__aexit__(exc_type, exc, tb)

    def locked(self) -> bool:
        return self._inner.locked()


@dataclass
class _Operation:
    name: str
    started_utc: str
    status: str | None = None
    error_code: str | None = None
    state: str = "running"
    receipt: str = ""
    detail: str = ""

    def note(self) -> str:
        parts = [f"operation={self.name}", f"state={self.state}", f"started={self.started_utc}"]
        for key in ("status", "error_code", "receipt", "detail"):
            if value := getattr(self, key):
                parts.append(f"{key}={value}")
        return " ".join(parts)


class SessionLifecycle:
    """Track one long operation; only its execution context may re-enter upstream."""

    def __init__(self) -> None:
        self._operation: _Operation | None = None
        self._directory: str | None = None
        # Upstream connect spawns a shielded child task that must inherit ownership.
        self._owner: ContextVar[_Operation | None] = ContextVar("operation_owner", default=None)

    def guarded_lock(self, inner: asyncio.Lock) -> _OperationLock:
        return _OperationLock(inner, self)

    def busy_error(self) -> OperationInProgressError | None:
        operation = self._operation
        if operation is None or operation.state != "running" or self._owner.get() is operation:
            return None
        return OperationInProgressError(
            f"{operation.name} is still running; call session_status and wait until state=finished"
        )

    def refuse_if_busy(self) -> None:
        if error := self.busy_error():
            raise error

    def running_name(self) -> str | None:
        operation = self._operation
        return operation.name if operation is not None and operation.state == "running" else None

    @asynccontextmanager
    async def track(self, name: str, *, cwd: Any = None):
        self.refuse_if_busy()
        if self.running_name() is not None:
            raise RuntimeError("an operation cannot start another tracked operation")
        if cwd:
            self._directory = str(cwd)
        started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        operation = self._operation = _Operation(name, started)
        owner = self._owner.set(operation)
        try:
            yield lambda result: self._finish(operation, result)
        except BaseException as exc:
            self._finish(operation, exc=exc)
            raise
        finally:
            self._owner.reset(owner)

    def _finish(self, operation: _Operation, result: Any = None, *, exc: BaseException | None = None) -> None:
        if self._operation is not operation or operation.state != "running":
            return
        operation.state = "finished"
        operation.status = "error" if exc is not None else getattr(result, "status", None)
        operation.error_code = type(exc).__name__ if exc is not None else getattr(result, "error_code", None)
        stdout = str(getattr(result, "stdout", None) or "")[-8192:]
        stderr = (str(exc) if exc is not None else str(getattr(result, "stderr", None) or ""))[-8192:]
        diagnostics = parse_solver_output(f"{stdout}\n{stderr}")
        if diagnostics.get("headline") and not operation.detail:
            operation.detail = str(diagnostics["headline"])[:180]
        directory = (
            Path(self._directory) if self._directory and Path(self._directory).is_dir()
            else fallback_directory()
        )
        error_class = None
        if operation.status == "error":
            error_class = (
                "busy"
                if isinstance(exc, OperationInProgressError)
                else "internal"
            )
        payload: dict[str, Any] = {
            "name": operation.name, "state": operation.state, "started_utc": operation.started_utc,
            "status": operation.status, "error_code": operation.error_code,
            "error_class": error_class,
            "stdout": stdout, "stderr": stderr,
            "diagnostics": diagnostics,
        }
        if actor_role := os.getenv("OMP_ACTOR_ROLE", "").strip():
            payload["actor_role"] = actor_role
        if handoff_id := os.getenv("OMP_ACTIVE_HANDOFF_ID", "").strip():
            payload["handoff_id"] = handoff_id
        try:
            target = write_receipt(directory, operation.name, payload)
        except OSError as exc:
            operation.detail = f"receipt_write_failed: {type(exc).__name__}: {exc}"[:180]
        else:
            operation.receipt = str(target)

    def notes(self) -> list[str]:
        return [self._operation.note()] if self._operation is not None else []

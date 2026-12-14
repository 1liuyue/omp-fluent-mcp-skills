"""Pydantic / ``FluentMCPError`` bridge for the Error Evidence Receipt (ER-1).

:mod:`error_receipt` owns the zero-Fluent schema.  This module is the solve-side
bridge that keeps upstream ``TypedError`` and ``FluentMCPError`` contracts
working while carrying the producer-declared class and recovery directive.

The classes here are deliberately thin: they add fields and a projection, never
a code-to-class table.  A producer declares ``error_class`` and ``recovery`` on
its error subclass (or passes them to :func:`from_typed_error`).  The guard also
persists every returned error envelope through
:func:`error_receipt.persist_result_error_evidence`, so run-bound failures reach
the Evidence Store and no-run failures stay explicitly ephemeral.
"""
from __future__ import annotations

import functools
import inspect
from typing import Any

from ansys.fluent.mcp.common.errors import (
    BackendUnavailableError,
    DiscoveryError,
    FluentMCPError,
    InvalidArgumentsError,
    NotConnectedError,
    UpstreamError,
)
from pydantic import Field, model_validator
from ansys.fluent.mcp.common.models import ConnectResult, RunCodeResult, TypedError

from .error_receipt import (
    ERROR_CLASSES,
    RECOVERY_KINDS,
    ErrorClass,
    SCHEMA_VERSION,
    error_envelope,
    persist_result_error_evidence,
    recovery_directive,
    sanitize_details,
    sanitize_message,
    trim_diagnostic,
)


class ErrorReceipt(TypedError):
    """Upstream ``TypedError`` plus the canonical receipt fields.

    Subclassing the Pydantic model keeps existing ``.model_dump()`` callers
    working while carrying producer-declared classification across the wire.
    """

    schema_version: str = SCHEMA_VERSION
    error_class: ErrorClass
    recovery: dict[str, Any]
    tool: str | None = None
    route: str | None = None
    receipt: str | None = None
    receipt_id: str | None = None
    ephemeral: bool = False

    @model_validator(mode="after")
    def _sanitize(self) -> "ErrorReceipt":
        if self.recovery.get("kind") not in RECOVERY_KINDS:
            raise ValueError("recovery must be a typed directive from recovery_directive()")
        safe_message = sanitize_message(self.message)
        clean, diagnostic = sanitize_details(
            self.details,
            raw_message=self.message,
            safe_message=safe_message,
        )
        if diagnostic:
            clean["diagnostic"] = diagnostic
        self.message = safe_message
        self.details = clean
        if "ephemeral" not in self.model_fields_set and self.receipt is None:
            self.ephemeral = True
        return self

    def envelope(self) -> dict[str, Any]:
        """Project to the canonical dict envelope (identity included when set)."""
        return error_envelope(
            error_code=self.error_code,
            message=self.message,
            error_class=self.error_class,
            recovery=self.recovery,
            details=self.details,
            tool=self.tool,
            route=self.route,
            receipt=self.receipt,
            receipt_id=self.receipt_id,
            ephemeral=self.ephemeral,
        )


class _EnvelopeModelFields:
    """Canonical receipt fields shared by upstream result-model subclasses."""

    schema_version: str = SCHEMA_VERSION
    error_class: ErrorClass
    recovery: dict[str, Any]
    details: dict[str, Any] = Field(default_factory=dict)
    tool: str | None = None
    route: str | None = None
    receipt: str | None = None
    receipt_id: str | None = None
    ephemeral: bool = False

    def envelope(self) -> dict[str, Any]:
        return error_envelope(
            error_code=self.error_code or "internal_error",
            message=self.message or "tool failed",
            error_class=self.error_class,
            recovery=self.recovery,
            details=self.details,
            tool=self.tool,
            route=self.route,
            receipt=self.receipt,
            receipt_id=self.receipt_id,
            ephemeral=self.ephemeral,
        )


class RunCodeErrorResult(_EnvelopeModelFields, RunCodeResult):
    """Canonical error envelope carried on the ``RunCodeResult`` surface."""

    status: Any = "error"

    @model_validator(mode="after")
    def _sanitize(self) -> "RunCodeErrorResult":
        if self.recovery.get("kind") not in RECOVERY_KINDS:
            raise ValueError("recovery must be a typed directive from recovery_directive()")
        raw = self.message or ""
        message = sanitize_message(raw)
        clean, diagnostic = sanitize_details(
            self.details, raw_message=raw, safe_message=message
        )
        if diagnostic:
            clean["diagnostic"] = diagnostic
        self.message = message
        self.details = clean
        if "ephemeral" not in self.model_fields_set and self.receipt is None:
            self.ephemeral = True
        return self


class ConnectErrorResult(_EnvelopeModelFields, ConnectResult):
    """Canonical error envelope carried on the ``ConnectResult`` surface."""

    status: Any = "error"

    @model_validator(mode="after")
    def _sanitize(self) -> "ConnectErrorResult":
        if self.recovery.get("kind") not in RECOVERY_KINDS:
            raise ValueError("recovery must be a typed directive from recovery_directive()")
        raw = self.message or ""
        message = sanitize_message(raw)
        clean, diagnostic = sanitize_details(
            self.details, raw_message=raw, safe_message=message
        )
        if diagnostic:
            clean["diagnostic"] = diagnostic
        self.message = message
        self.details = clean
        if "ephemeral" not in self.model_fields_set and self.receipt is None:
            self.ephemeral = True
        return self


def run_code_error_result(
    *,
    error_code: str,
    message: str,
    error_class: str,
    recovery: dict[str, Any],
    details: dict[str, Any] | None = None,
    stdout: str = "",
    stderr: str = "",
    return_value: Any = None,
    warnings: list[str] | None = None,
    **projection: Any,
) -> RunCodeErrorResult:
    envelope = error_envelope(
        error_code=error_code,
        message=message,
        error_class=error_class,
        recovery=recovery,
        details=details,
        **projection,
    )
    return RunCodeErrorResult(
        error_code=envelope["error_code"],
        message=envelope["message"],
        error_class=envelope["error_class"],
        recovery=envelope["recovery"],
        details=envelope["details"],
        stdout=stdout or "",
        stderr=stderr or "",
        return_value=return_value,
        warnings=list(warnings or []),
        tool=envelope.get("tool"),
        route=envelope.get("route"),
        receipt=envelope["receipt"],
        receipt_id=envelope.get("receipt_id"),
        ephemeral=envelope["ephemeral"],
    )


def coerce_run_code_result(
    result: Any,
    *,
    error_class: str = "internal",
    recovery: dict[str, Any] | None = None,
) -> Any:
    """Convert a plain upstream error ``RunCodeResult`` into the receipt model."""
    if not isinstance(result, RunCodeResult) or result.status != "error":
        return result
    if isinstance(result, RunCodeErrorResult):
        return result
    return run_code_error_result(
        error_code=result.error_code or "internal_error",
        message=result.message or result.stderr or "run_code failed",
        error_class=error_class,
        recovery=recovery or recovery_directive("retry", retryable=True),
        details={"diagnostic": {"stderr": result.stderr}} if result.stderr else None,
        stdout=result.stdout,
        stderr=result.stderr,
        return_value=result.return_value,
        warnings=result.warnings,
    )


def connect_error_result(
    *,
    error_code: str,
    message: str,
    error_class: str,
    recovery: dict[str, Any],
    details: dict[str, Any] | None = None,
    backend_kind: str | None = None,
    endpoint: str | None = None,
    candidates: list[Any] | None = None,
    **projection: Any,
) -> ConnectErrorResult:
    envelope = error_envelope(
        error_code=error_code,
        message=message,
        error_class=error_class,
        recovery=recovery,
        details=details,
        **projection,
    )
    return ConnectErrorResult(
        error_code=envelope["error_code"],
        message=envelope["message"],
        backend_kind=backend_kind,
        endpoint=endpoint,
        candidates=list(candidates or []),
        error_class=envelope["error_class"],
        recovery=envelope["recovery"],
        details=envelope["details"],
        tool=envelope.get("tool"),
        route=envelope.get("route"),
        receipt=envelope["receipt"],
        receipt_id=envelope.get("receipt_id"),
        ephemeral=envelope["ephemeral"],
    )


def coerce_connect_result(result: Any, *, backend_kind: str | None = None) -> Any:
    """Convert a plain upstream error ``ConnectResult`` into the receipt model."""
    if not isinstance(result, ConnectResult) or result.status != "error":
        return result
    if isinstance(result, ConnectErrorResult):
        return result
    return connect_error_result(
        error_code=result.error_code or "connect_failed",
        message=result.message or "connect failed",
        error_class="unavailable",
        recovery=recovery_directive("reconnect", retryable=True),
        backend_kind=result.backend_kind or backend_kind,
        endpoint=result.endpoint,
        candidates=result.candidates,
    )


class ReceiptError(FluentMCPError):
    """Base for typed errors whose producer declares class and recovery."""

    error_class: ErrorClass = "internal"
    recovery: dict[str, Any] | None = None
    tool: str | None = None
    route: str | None = None

    def to_typed(self) -> ErrorReceipt:
        """Convert to the canonical typed receipt, preserving Pydantic parity."""
        recovery = _valid_recovery(self.recovery) or recovery_directive("none")
        return ErrorReceipt(
            error_code=self.error_code,
            message=self.message,
            details=dict(self.details),
            error_class=self.error_class,
            recovery=dict(recovery),
            tool=self.tool,
            route=self.route,
        )


def _valid_recovery(value: Any) -> dict[str, Any] | None:
    if isinstance(value, dict) and value.get("kind") in RECOVERY_KINDS:
        return dict(value)
    return None


def exception_declaration(exc: BaseException) -> tuple[str, dict[str, Any]]:
    """Return the producer-declared class/recovery for a raised exception.

    Classification is carried by the exception itself (``ReceiptError``).
    Upstream ``FluentMCPError`` types have no declared class, so the known
    upstream exception kinds are declared here by type, never by private
    error-code table.
    """
    declared_class = getattr(exc, "error_class", None)
    if isinstance(declared_class, str) and declared_class in ERROR_CLASSES:
        recovery = _valid_recovery(getattr(exc, "recovery", None)) or recovery_directive("none")
        return declared_class, recovery
    if isinstance(exc, InvalidArgumentsError):
        return "precondition", recovery_directive("fix_arguments")
    if isinstance(exc, NotConnectedError):
        return "unavailable", recovery_directive(
            "reconnect",
            retryable=True,
            next_tool="connect",
            hint="Connect to a live session and retry the tool.",
        )
    if isinstance(exc, BackendUnavailableError):
        return "unavailable", recovery_directive("retry", retryable=True)
    if isinstance(exc, UpstreamError):
        return "unavailable", recovery_directive("retry", retryable=True)
    if isinstance(exc, DiscoveryError):
        return "probe", recovery_directive("retry", retryable=True)
    if isinstance(exc, FluentMCPError):
        return "internal", recovery_directive("none")
    return "internal", recovery_directive("none")


def exception_envelope(
    exc: BaseException,
    *,
    tool: str | None = None,
    route: str | None = None,
) -> dict[str, Any]:
    """Project one raised exception to the canonical Error Evidence Receipt."""
    if isinstance(exc, FluentMCPError):
        error_class, recovery = exception_declaration(exc)
        code = str(getattr(exc, "error_code", None) or "internal_error")
        message = str(getattr(exc, "message", None) or exc or "tool failed")
        details = dict(getattr(exc, "details", None) or {})
        return error_envelope(
            error_code=code,
            message=message,
            error_class=error_class,
            recovery=recovery,
            details=details,
            tool=tool,
            route=route,
        )
    return error_envelope(
        error_code="internal_error",
        message="An internal error occurred while executing the tool.",
        error_class="internal",
        recovery=recovery_directive("none"),
        details={
            "diagnostic": {
                "exception": type(exc).__name__,
                "message": trim_diagnostic(str(exc)),
            }
        },
        tool=tool,
        route=route,
    )


def _coerce_typed(
    result: Any,
    *,
    tool: str | None = None,
    route: str | None = None,
) -> Any:
    """Project a typed error without inventing producer classification.

    An ``ErrorReceipt`` passes through with identity only.  A plain
    ``TypedError`` is projected with its own declared ``error_class`` and
    ``recovery`` when both are present.  An undeclared ``TypedError`` is a
    guard-owned failure: its original code/message stay in the trimmed
    diagnostic instead of being relabeled as a classified producer error.
    """
    if isinstance(result, ErrorReceipt):
        if result.tool is None:
            result.tool = tool
        if result.route is None:
            result.route = route
        return result
    if not isinstance(result, TypedError):
        return result
    declared_class = getattr(result, "error_class", None)
    declared_recovery = _valid_recovery(getattr(result, "recovery", None))
    if (
        isinstance(declared_class, str)
        and declared_class in ERROR_CLASSES
        and declared_recovery is not None
    ):
        return ErrorReceipt(
            error_code=result.error_code,
            message=result.message,
            details=dict(result.details),
            error_class=declared_class,
            recovery=declared_recovery,
            tool=tool,
            route=route,
        )
    return ErrorReceipt(
        error_code="unclassified_typed_error",
        message="The tool returned a typed error without producer classification.",
        details={
            "diagnostic": {
                "error_code": result.error_code,
                "message": trim_diagnostic(result.message),
            }
        },
        error_class="internal",
        recovery=recovery_directive(
            "escalate_human",
            hint="Review the unclassified typed error diagnostic before retrying.",
        ),
        tool=tool,
        route=route,
    )


def _stamp_guard_identity(
    result: Any,
    *,
    tool: str | None,
    route: str | None,
) -> Any:
    if callable(getattr(result, "envelope", None)) and hasattr(result, "tool"):
        if result.tool is None:
            result.tool = tool
        if result.route is None:
            result.route = route
        return result
    if isinstance(result, dict) and result.get("status") == "error":
        if "error_code" in result or "error_class" in result:
            stamped = dict(result)
            stamped.setdefault("tool", tool)
            stamped.setdefault("route", route)
            return stamped
    return result


def receipt_guard(
    func: Any = None,
    *,
    tool: str | None = None,
    route: str | None = None,
):
    """One exception-to-receipt conversion layer for tool handlers.

    The guard catches producer exceptions and returns the canonical envelope;
    it never wraps an already-typed receipt a second time.
    """
    def decorate(fn: Any) -> Any:
        resolved_tool = tool or getattr(fn, "__name__", None)
        if route is None:
            from .tool_registry import COMPAT_ROUTE

            resolved_route = COMPAT_ROUTE
        else:
            resolved_route = route
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                try:
                    result = await fn(*args, **kwargs)
                    result = _coerce_typed(
                        result, tool=resolved_tool, route=resolved_route
                    )
                    result = _stamp_guard_identity(
                        result, tool=resolved_tool, route=resolved_route
                    )
                except Exception as exc:  # noqa: BLE001 - canonical failure envelope
                    result = exception_envelope(
                        exc, tool=resolved_tool, route=resolved_route
                    )
                return persist_result_error_evidence(result, arguments=kwargs)

            return async_wrapper

        @functools.wraps(fn)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                result = _coerce_typed(
                    fn(*args, **kwargs), tool=resolved_tool, route=resolved_route
                )
                result = _stamp_guard_identity(
                    result, tool=resolved_tool, route=resolved_route
                )
            except Exception as exc:  # noqa: BLE001 - canonical failure envelope
                result = exception_envelope(
                    exc, tool=resolved_tool, route=resolved_route
                )
            return persist_result_error_evidence(result, arguments=kwargs)

        return wrapper

    if func is None:
        return decorate
    return decorate(func)


def from_typed_error(
    error: TypedError,
    *,
    error_class: str,
    recovery: dict[str, Any],
    tool: str | None = None,
    route: str | None = None,
    **projection: Any,
) -> dict[str, Any]:
    """Project any upstream TypedError to the envelope with declared class."""
    return error_envelope(
        error_code=error.error_code,
        message=error.message,
        error_class=error_class,
        recovery=recovery,
        details=error.details,
        tool=tool,
        route=route,
        **projection,
    )


__all__ = [
    "ConnectErrorResult",
    "ErrorReceipt",
    "ReceiptError",
    "RunCodeErrorResult",
    "coerce_connect_result",
    "coerce_run_code_result",
    "connect_error_result",
    "exception_declaration",
    "exception_envelope",
    "from_typed_error",
    "receipt_guard",
    "run_code_error_result",
]

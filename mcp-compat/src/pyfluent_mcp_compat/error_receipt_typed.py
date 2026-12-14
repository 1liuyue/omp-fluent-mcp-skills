"""Pydantic / ``FluentMCPError`` bridge for the Error Evidence Receipt (ER-1).

:mod:`error_receipt` owns the zero-Fluent schema.  This module is the solve-side
bridge that keeps upstream ``TypedError`` and ``FluentMCPError`` contracts
working while carrying the producer-declared class and recovery directive.

The classes here are deliberately thin: they add fields and a projection, never
a code-to-class table.  A producer declares ``error_class`` and ``recovery`` on
its error subclass (or passes them to :func:`from_typed_error`).
"""
from __future__ import annotations

from typing import Any

from ansys.fluent.mcp.common.errors import FluentMCPError
from ansys.fluent.mcp.common.models import TypedError

from .error_receipt import (
    ErrorClass,
    SCHEMA_VERSION,
    error_envelope,
    recovery_directive,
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
    ephemeral: bool = False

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
            ephemeral=self.ephemeral,
        )


class ReceiptError(FluentMCPError):
    """Base for typed errors whose producer declares class and recovery."""

    error_class: ErrorClass = "internal"
    recovery: dict[str, Any] | None = None

    def to_typed(self) -> ErrorReceipt:
        """Convert to the canonical typed receipt, preserving Pydantic parity."""
        recovery = self.recovery or recovery_directive("none")
        return ErrorReceipt(
            error_code=self.error_code,
            message=self.message,
            details=dict(self.details),
            error_class=self.error_class,
            recovery=dict(recovery),
        )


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


__all__ = ["ErrorReceipt", "ReceiptError", "from_typed_error"]

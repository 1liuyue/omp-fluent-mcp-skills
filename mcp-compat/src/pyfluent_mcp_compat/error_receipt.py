"""Canonical Error Evidence Receipt schema (ER-1).

One envelope for every MCP failure path::

    schema_version, status, error_code, error_class, message,
    tool, route, recovery, details, receipt, ephemeral

The finite error class and recovery directive sets live here, next to the
envelope that consumes them.  Classification is **producer-declared**: the
failure point passes ``error_class`` and ``recovery`` to :func:`error_envelope`.
There is deliberately no error-code lookup table in this module or in the
registration adapter; a new producer code never silently becomes ``unknown``.

This module is the zero-Fluent schema surface: it imports nothing from
``ansys.fluent.mcp`` so the toolkit server can build companion error envelopes
without pulling in the Fluent MCP stack.  The Pydantic/``TypedError`` bridge
lives in :mod:`error_receipt_typed`.

Identity (``tool`` / ``route``) is supplied by the Tool Surface binding seam and
is never inferred from an error code.  Persistence (``receipt`` locator /
``ephemeral``) is only carried as evidence metadata here; ER-3 owns writing.
Sanitization of ``details`` is ER-2.
"""
from __future__ import annotations

from typing import Any, Literal, get_args

SCHEMA_VERSION = "1.0"

ErrorClass = Literal[
    "precondition",
    "validation",
    "probe",
    "configuration",
    "unavailable",
    "busy",
    "output",
    "integrity",
    "permission",
    "internal",
]
RecoveryKind = Literal[
    "retry",
    "wait",
    "fix_arguments",
    "confirm",
    "reconnect",
    "rollback",
    "escalate_human",
    "none",
]

#: Finite, versioned classification set.  Derived from the wire types so a new
#: class cannot drift between the schema and the runtime check.
ERROR_CLASSES: frozenset[str] = frozenset(get_args(ErrorClass))
RECOVERY_KINDS: frozenset[str] = frozenset(get_args(RecoveryKind))

#: Every canonical field, in wire order.  Useful for parity tests and for
#: consumers that must not branch on the server that produced a failure.
ENVELOPE_FIELDS: tuple[str, ...] = (
    "schema_version",
    "status",
    "error_code",
    "error_class",
    "message",
    "tool",
    "route",
    "recovery",
    "details",
    "receipt",
    "ephemeral",
)


def recovery_directive(
    kind: str,
    *,
    retryable: bool = False,
    next_tool: str | None = None,
    next_tool_args: dict[str, Any] | None = None,
    hint: str | None = None,
    confirm_with: dict[str, Any] | None = None,
    wait_seconds: float | None = None,
) -> dict[str, Any]:
    """Build one typed recovery directive; reject unknown directive kinds."""
    if kind not in RECOVERY_KINDS:
        raise ValueError(
            f"unknown recovery directive {kind!r}; expected one of {sorted(RECOVERY_KINDS)}"
        )
    directive: dict[str, Any] = {"kind": kind}
    if retryable:
        directive["retryable"] = True
    if next_tool is not None:
        directive["next_tool"] = next_tool
    if next_tool_args is not None:
        directive["next_tool_args"] = dict(next_tool_args)
    if hint is not None:
        directive["hint"] = hint
    if confirm_with is not None:
        directive["confirm_with"] = dict(confirm_with)
    if wait_seconds is not None:
        directive["wait_seconds"] = wait_seconds
    return directive


def _validate(error_class: str, recovery: dict[str, Any]) -> None:
    if error_class not in ERROR_CLASSES:
        raise ValueError(
            f"unknown error class {error_class!r}; expected one of {sorted(ERROR_CLASSES)}"
        )
    if not isinstance(recovery, dict) or recovery.get("kind") not in RECOVERY_KINDS:
        raise ValueError("recovery must be a typed directive from recovery_directive()")


def error_envelope(
    *,
    error_code: str,
    message: str,
    error_class: str,
    recovery: dict[str, Any],
    details: dict[str, Any] | None = None,
    tool: str | None = None,
    route: str | None = None,
    receipt: str | None = None,
    ephemeral: bool = False,
    **projection: Any,
) -> dict[str, Any]:
    """Build the canonical error envelope.

    ``error_class`` and ``recovery`` are required producer declarations.  Any
    extra keyword fields are compatibility projections (for example the legacy
    ``not_connected`` recovery fields); they never replace a core field.
    """
    _validate(error_class, recovery)
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "status": "error",
        "error_code": error_code,
        "error_class": error_class,
        "message": message,
        "recovery": dict(recovery),
        "details": dict(details or {}),
        "receipt": receipt,
        "ephemeral": bool(ephemeral),
    }
    if tool is not None:
        payload["tool"] = tool
    if route is not None:
        payload["route"] = route
    for key, value in projection.items():
        if key not in payload:
            payload[key] = value
    return payload


def from_not_connected(
    payload: dict[str, Any],
    *,
    tool: str,
    route: str,
    error_class: str = "unavailable",
    recovery: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert a legacy ``not_connected`` payload to the canonical envelope.

    The legacy recovery fields stay at the top level as a compatibility
    projection so automatic reconnect clients do not regress.
    """
    message = str(payload.get("message") or f"Tool {tool!r} needs a live session.")
    directive = recovery or recovery_directive(
        "reconnect",
        retryable=True,
        next_tool=payload.get("next_tool"),
        next_tool_args=payload.get("next_tool_args"),
        hint=payload.get("hint"),
    )
    projection = {
        key: payload[key]
        for key in (
            "ok",
            "retryable",
            "next_tool",
            "next_tool_args",
            "next_tool_choices",
            "hint",
            "product",
            "activate_tool",
            "activate_args",
        )
        if key in payload
    }
    details = {
        k: v
        for k, v in payload.items()
        if k not in projection and k not in ENVELOPE_FIELDS
    }
    return error_envelope(
        error_code=payload.get("error_code", "not_connected"),
        message=message,
        error_class=error_class,
        recovery=directive,
        details=details,
        tool=tool,
        route=route,
        **projection,
    )


__all__ = [
    "ENVELOPE_FIELDS",
    "ERROR_CLASSES",
    "RECOVERY_KINDS",
    "SCHEMA_VERSION",
    "ErrorClass",
    "RecoveryKind",
    "error_envelope",
    "from_not_connected",
    "recovery_directive",
]

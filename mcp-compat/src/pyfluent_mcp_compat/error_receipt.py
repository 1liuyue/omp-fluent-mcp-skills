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
Public messages are sanitized (no absolute paths, server-info, license-like
strings or full stderr); bounded raw diagnostics stay under
``details["diagnostic"]``.
"""
from __future__ import annotations

import functools
import inspect
import re
from typing import Any, Literal, get_args

SCHEMA_VERSION = "1.0"

#: Public ``message`` is caller-facing: bounded, single-line, redacted.
SAFE_MESSAGE_LIMIT = 240
#: Raw diagnostics are preserved only in a bounded, separate bucket.
DIAGNOSTIC_LIMIT = 512
DIAGNOSTIC_KEYS: frozenset[str] = frozenset(
    {
        "stderr",
        "stdout",
        "stderr_tail",
        "stdout_tail",
        "traceback",
        "diagnostic",
        "exception",
        "child_error",
        "raw_message",
    }
)

_SERVER_INFO_PATTERNS = (
    re.compile(
        r"(?i)\bserver[-_ ]?info(?:[-_ ]?(?:file|path|json|data))?\b"
        r"\s*[:=]?\s*[^\n;]*"
    ),
    re.compile(
        r"(?i)\b(?:server_info_file|cortex_pid|cortex_host|cortex_port|"
        r"fluent_host|cortex_pid|server_pid|workbench_process_pid)\b"
        r"\s*[:=]?\s*[^\s,;]*"
    ),
    re.compile(
        r"(?i)\b(?:host|ip|port)\s*[=:]\s*[^\s,;]*"
    ),
    re.compile(r"(?i)\{\s*\"?(?:ip|host|port|server_info)\"?\s*:\s*[^}]*\}"),
)
_LICENSE_PATTERNS = (
    re.compile(
        r"(?i)\b[A-Z0-9_]*(?:LICENSE|LICENCE)[A-Z0-9_]*\s*=\s*\"?[^\s,;\"']+\"?"
    ),
    re.compile(r"(?i)\b\d{2,5}@[A-Za-z0-9._-]+(?::\d+)?\b"),
    re.compile(
        r"(?i)\b(?:ansyslmd|flexnet|flexlm|shared_web_license_server|"
        r"license\s+(?:manager|server|file)|licence\s+(?:manager|server|file))"
        r"[^\n;]*"
    ),
    re.compile(r"(?i)\b(?:license|licence)\b[^\n,;]*"),
)
_UNC_PATH_PATTERN = re.compile(r"\\\\[^\s\"'<>|,;]+|(?<!:)//[^\s\"'<>|,;]+")
_WIN_PATH_PATTERN = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/][^\s\"'<>|,;]*")
_POSIX_PATH_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_:/])/(?=[^\s\"'<>|,;/])[^\s\"'<>|,;]*"
)
_WS_PATTERN = re.compile(r"\s+")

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


def _redact_public(text: str) -> str:
    redacted = text
    for pattern in _SERVER_INFO_PATTERNS:
        redacted = pattern.sub("<redacted>", redacted)
    for pattern in _LICENSE_PATTERNS:
        redacted = pattern.sub("<redacted>", redacted)
    redacted = _UNC_PATH_PATTERN.sub("<path>", redacted)
    redacted = _WIN_PATH_PATTERN.sub("<path>", redacted)
    redacted = _POSIX_PATH_PATTERN.sub("<path>", redacted)
    return redacted


def sanitize_message(message: Any, *, limit: int = SAFE_MESSAGE_LIMIT) -> str:
    """Return a caller-safe, single-line, bounded message."""
    text = "" if message is None else str(message)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    safe = lines[0] if len(lines) == 1 else f"{lines[0]} [details truncated]"
    safe = _WS_PATTERN.sub(" ", _redact_public(safe)).strip()
    if len(safe) > limit:
        safe = safe[: max(1, limit - 3)].rstrip() + "..."
    return safe


def trim_diagnostic(value: Any, *, limit: int = DIAGNOSTIC_LIMIT) -> Any:
    """Bound one raw diagnostic value while keeping the tail (most recent)."""
    if isinstance(value, dict):
        return {str(k): trim_diagnostic(v, limit=limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [trim_diagnostic(item, limit=limit) for item in value[:50]]
    if not isinstance(value, str):
        return value
    text = value.strip()
    if len(text) <= limit:
        return text
    return "..." + text[-(limit - 3) :]


def _split_diagnostics(
    details: dict[str, Any] | None,
    raw_message: str,
    safe_message: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    clean: dict[str, Any] = {}
    diagnostic: dict[str, Any] = {}
    for key, value in (details or {}).items():
        if key in DIAGNOSTIC_KEYS or key.endswith("_tail"):
            if key == "diagnostic" and isinstance(value, dict):
                for sub_key, sub_value in value.items():
                    diagnostic[sub_key] = trim_diagnostic(sub_value)
            else:
                diagnostic[key] = trim_diagnostic(value)
            continue
        clean[key] = value
    if safe_message != raw_message:
        diagnostic.setdefault("message", trim_diagnostic(raw_message))
    return clean, diagnostic


def sanitize_details(
    details: dict[str, Any] | None,
    *,
    raw_message: str = "",
    safe_message: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split safe details from bounded diagnostics."""
    message = sanitize_message(raw_message) if safe_message is None else safe_message
    return _split_diagnostics(details, raw_message, message)


def error_output_schema() -> dict[str, Any]:
    """JSON schema every MCP tool output schema accepts for the error envelope."""
    return {
        "type": "object",
        "properties": {
            "schema_version": {"const": SCHEMA_VERSION},
            "status": {"const": "error"},
            "error_code": {"type": "string"},
            "error_class": {"enum": sorted(ERROR_CLASSES)},
            "message": {"type": "string"},
            "tool": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "route": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "recovery": {
                "type": "object",
                "properties": {"kind": {"enum": sorted(RECOVERY_KINDS)}},
                "required": ["kind"],
            },
            "details": {"type": "object"},
            "receipt": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            "ephemeral": {"type": "boolean"},
        },
        "required": [
            "schema_version",
            "status",
            "error_code",
            "error_class",
            "message",
            "recovery",
            "details",
            "receipt",
            "ephemeral",
        ],
        "additionalProperties": True,
    }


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
    raw_message = "" if message is None else str(message)
    safe_message = sanitize_message(raw_message)
    clean_details, diagnostic = _split_diagnostics(details, raw_message, safe_message)
    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "status": "error",
        "error_code": error_code,
        "error_class": error_class,
        "message": safe_message,
        "recovery": dict(recovery),
        "details": clean_details,
        "receipt": receipt,
        "ephemeral": bool(ephemeral),
    }
    if tool is not None:
        payload["tool"] = tool
    if route is not None:
        payload["route"] = route
    for key, value in projection.items():
        if key in payload:
            continue
        if key in DIAGNOSTIC_KEYS or key.endswith("_tail"):
            bounded = trim_diagnostic(value)
            payload[key] = bounded
            if key not in diagnostic:
                diagnostic[key] = bounded
            continue
        payload[key] = value
    if diagnostic:
        payload["details"]["diagnostic"] = diagnostic
    return payload


def guard_errors(func: Any) -> Any:
    """Convert uncaught handler exceptions into a canonical error envelope.

    Zero-Fluent companion guard: toolkit handlers never import the solve
    stack.  Producer exceptions that already declare a class pass it through;
    anything else is reported as an internal error with a bounded diagnostic.
    """
    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await func(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - canonical failure envelope
                return _exception_error_envelope(exc)

        return async_wrapper

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - canonical failure envelope
            return _exception_error_envelope(exc)

    return wrapper


def _exception_error_envelope(exc: BaseException) -> dict[str, Any]:
    code = getattr(exc, "error_code", None)
    error_class = getattr(exc, "error_class", None)
    recovery = getattr(exc, "recovery", None)
    if (
        isinstance(code, str)
        and code
        and isinstance(error_class, str)
        and error_class in ERROR_CLASSES
        and isinstance(recovery, dict)
        and recovery.get("kind") in RECOVERY_KINDS
    ):
        details = getattr(exc, "details", None)
        return error_envelope(
            error_code=code,
            message=str(getattr(exc, "message", None) or exc),
            error_class=error_class,
            recovery=dict(recovery),
            details=details if isinstance(details, dict) else None,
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
    )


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
    "DIAGNOSTIC_LIMIT",
    "DIAGNOSTIC_KEYS",
    "ENVELOPE_FIELDS",
    "ERROR_CLASSES",
    "RECOVERY_KINDS",
    "SAFE_MESSAGE_LIMIT",
    "SCHEMA_VERSION",
    "ErrorClass",
    "RecoveryKind",
    "error_envelope",
    "error_output_schema",
    "from_not_connected",
    "guard_errors",
    "recovery_directive",
    "sanitize_details",
    "sanitize_message",
    "trim_diagnostic",
]

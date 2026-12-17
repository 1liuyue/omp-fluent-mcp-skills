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
is never inferred from an error code.  Persistence lives in
:func:`persist_error_receipt`: a run-bound failure goes through the Evidence
Store's ``RunArtifactStore.commit_receipt`` (versioned locator, manifest and
outputs registration) while a failure with no run is written to the explicitly
ephemeral receipt home and never enters formal run evidence.
Public messages are sanitized (no absolute paths, server-info, license-like
strings or full stderr); bounded raw diagnostics stay under
``details["diagnostic"]``.
"""
from __future__ import annotations

import functools
import inspect
import math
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

#: Wire parameters that bind one MCP call to a run's Evidence Store.  The
#: explicit receipt destination wins over the run being operated on.
RUN_CONTEXT_KEYS: tuple[str, ...] = ("receipt_run_dir", "run_dir")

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
            "receipt_id": {"anyOf": [{"type": "string"}, {"type": "null"}]},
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
    ephemeral: bool | None = None,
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
        # A failure without a persisted locator is explicitly ephemeral: it is
        # never evidence a caller may mistake for formal run evidence.
        "ephemeral": (receipt is None) if ephemeral is None else bool(ephemeral),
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


def run_context(arguments: dict[str, Any] | None) -> str | None:
    """Return the run directory declared by one MCP call's wire arguments.

    Dispatcher tools carry the real sub-tool arguments under ``params``, so the
    nested mapping is inspected after the top-level wire parameters.
    """
    if not isinstance(arguments, dict):
        return None
    for source in (arguments, arguments.get("params")):
        if not isinstance(source, dict):
            continue
        for key in RUN_CONTEXT_KEYS:
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return value
    return None


def _json_safe(value: Any) -> Any:
    """Project one evidence payload onto strict JSON without dropping fields."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return [_json_safe(item) for item in sorted(value, key=str)]
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return trim_diagnostic(str(value))


def _evidence_io() -> Any:
    """Import the Evidence Store lazily so the toolkit stays Fluent-free/cheap."""
    import sys
    from pathlib import Path

    pkg_root = Path(__file__).resolve().parents[1]
    if str(pkg_root) not in sys.path:
        sys.path.insert(0, str(pkg_root))
    from omp_platform import evidence_io

    return evidence_io


def _original_error_summary(original: dict[str, Any]) -> dict[str, Any]:
    """Preserve the producer failure that persistence could not record."""
    summary = {
        key: original[key]
        for key in ("error_code", "error_class", "message", "tool", "route")
        if original.get(key) is not None
    }
    if original.get("receipt_id") is not None:
        summary["receipt_id"] = original["receipt_id"]
    if original.get("details"):
        summary["details"] = original["details"]
    return summary


def _receipt_conflict_envelope(
    exc: BaseException, *, original: dict[str, Any]
) -> dict[str, Any]:
    """Return one structured integrity failure while preserving the conflict facts."""
    error = dict(getattr(exc, "error", None) or {})
    details: dict[str, Any] = {
        "receipt_id": error.get("receipt_id"),
        "existing_path": error.get("existing_path"),
        "original_error": _original_error_summary(original),
    }
    if error.get("existing_sha256"):
        details["existing_sha256"] = error["existing_sha256"]
    tool = original.get("tool")
    route = original.get("route")
    return error_envelope(
        error_code=str(error.get("error_code") or "receipt_conflict"),
        message=str(error.get("message") or exc),
        error_class="integrity",
        recovery=recovery_directive(
            "escalate_human",
            hint=(
                "no solver write occurred; inspect the existing receipt before "
                "requesting a new evidence record"
            ),
        ),
        details=details,
        tool=tool if isinstance(tool, str) else None,
        route=route if isinstance(route, str) else None,
    )


def _receipt_write_failed_envelope(
    exc: BaseException,
    *,
    original: dict[str, Any],
    diagnostic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return one integrity failure that never claims a formal receipt.

    ``diagnostic`` is an optional explicitly ephemeral copy of the original
    failure, offered only so the diagnostic trail is not lost.
    """
    details: dict[str, Any] = {"original_error": _original_error_summary(original)}
    if diagnostic:
        details["diagnostic_receipt"] = diagnostic.get("path")
        details["diagnostic_ephemeral"] = True
    tool = original.get("tool")
    route = original.get("route")
    return error_envelope(
        error_code="receipt_write_failed",
        message=f"error receipt persistence failed: {exc}",
        error_class="integrity",
        recovery=recovery_directive(
            "escalate_human",
            hint=(
                "inspect the run Evidence Store; this failure is not formally "
                "recorded and must not be treated as persisted evidence"
            ),
        ),
        details=details,
        tool=tool if isinstance(tool, str) else None,
        route=route if isinstance(route, str) else None,
        ephemeral=True,
    )


def _ephemeral_diagnostic_copy(
    evidence: Any,
    data: Any,
    *,
    tool: str,
    receipt_id: str | None,
) -> dict[str, Any] | None:
    """Best-effort explicitly ephemeral copy of a failure that could not be formalized."""
    try:
        return evidence.commit_ephemeral_receipt(
            data, tool=tool, receipt_id=receipt_id
        )
    except Exception:  # noqa: BLE001 - the write-failure envelope still reports it
        return None


def persist_error_receipt(
    envelope: dict[str, Any],
    *,
    run_dir: str | None = None,
    receipt_id: str | None = None,
) -> dict[str, Any]:
    """Persist one error envelope and stamp its locator/version identity.

    A run-bound envelope is committed through ``RunArtifactStore.commit_receipt``
    so it lands in the current Result Version's receipts, the manifest and the
    outputs index.  A failure with no run is committed to the ephemeral receipt
    home and explicitly marked ephemeral, never formal run evidence.  Repeated
    identical failures keep the original receipt (stable content ID); an explicit
    receipt ID reused for different content returns a structured integrity
    envelope instead of overwriting evidence.

    A provided ``run_dir`` is authoritative: when it is invalid, legacy, corrupt
    or unwritable the original failure is never silently downgraded to an
    ephemeral success.  The caller gets a ``receipt_write_failed`` integrity
    envelope preserving the original error; an explicitly marked ephemeral
    diagnostic copy is the only extra evidence written.
    """
    payload = dict(envelope)
    if payload.get("status") != "error":
        return payload
    tool = payload.get("tool")
    tool_name = tool if isinstance(tool, str) and tool else "unknown"
    if receipt_id is None:
        declared = payload.get("receipt_id")
        receipt_id = declared if isinstance(declared, str) and declared else None
    try:
        evidence = _evidence_io()
    except Exception as exc:  # noqa: BLE001 - report, never silently downgrade
        return _receipt_write_failed_envelope(exc, original=payload)
    try:
        data = _json_safe(payload)
    except Exception as exc:  # noqa: BLE001 - report, never silently downgrade
        return _receipt_write_failed_envelope(exc, original=payload)
    if run_dir:
        try:
            committed = evidence.RunArtifactStore(run_dir).commit_receipt(
                data,
                tool=tool_name,
                producer=tool_name,
                step="error",
                receipt_id=receipt_id,
                ephemeral=False,
            )
        except evidence.ReceiptConflictError as exc:
            return _receipt_conflict_envelope(exc, original=payload)
        except Exception as exc:  # noqa: BLE001 - invalid/legacy/corrupt/unwritable run
            diagnostic = _ephemeral_diagnostic_copy(
                evidence, data, tool=tool_name, receipt_id=receipt_id
            )
            return _receipt_write_failed_envelope(
                exc, original=payload, diagnostic=diagnostic
            )
    else:
        try:
            committed = evidence.commit_ephemeral_receipt(
                data, tool=tool_name, receipt_id=receipt_id
            )
        except evidence.ReceiptConflictError as exc:
            return _receipt_conflict_envelope(exc, original=payload)
        except Exception as exc:  # noqa: BLE001 - ephemeral evidence is unavailable
            return _receipt_write_failed_envelope(exc, original=payload)
    payload["receipt"] = committed.get("path")
    payload["receipt_id"] = committed.get("receipt_id")
    payload["ephemeral"] = bool(committed.get("ephemeral"))
    return payload


def persist_result_error_evidence(
    result: Any, *, arguments: dict[str, Any] | None = None
) -> Any:
    """Persist the error envelope carried by one tool result, preserving its type.

    The identity wrapper and the typed guard both call this after identity is
    stamped.  An already-persisted result is returned untouched, so a result can
    never be written twice.  A receipt conflict is the one case that replaces the
    producer error: evidence integrity must be visible to the caller.
    """
    typed = callable(getattr(result, "envelope", None)) and hasattr(result, "tool")
    if typed:
        envelope = result.envelope()
    elif isinstance(result, dict) and result.get("status") == "error":
        envelope = result
    else:
        return result
    if not isinstance(envelope, dict) or envelope.get("receipt"):
        return result
    if envelope.get("error_code") == "receipt_write_failed":
        # The persistence failure is the answer; retrying it would only repeat
        # the same failure and could hide the reason behind a second envelope.
        return result
    try:
        persisted = persist_error_receipt(
            envelope,
            run_dir=run_context(arguments),
            receipt_id=(
                envelope.get("receipt_id")
                if isinstance(envelope.get("receipt_id"), str)
                else None
            ),
        )
    except Exception:  # noqa: BLE001 - evidence writing must not hide the failure
        return result
    if typed and persisted.get("error_code") == envelope.get("error_code"):
        result.receipt = persisted.get("receipt")
        result.receipt_id = persisted.get("receipt_id")
        result.ephemeral = bool(persisted.get("ephemeral"))
        return result
    return persisted


def stamp_tool_identity(
    result: Any, *, tool: str | None, route: str | None
) -> Any:
    """Fill missing ``tool``/``route`` identity without rewriting producer semantics."""
    if callable(getattr(result, "envelope", None)) and hasattr(result, "tool"):
        if result.tool is None:
            result.tool = tool
        if result.route is None:
            result.route = route
        return result
    if not isinstance(result, dict):
        return result
    stamped = dict(result)
    stamped.setdefault("tool", tool)
    stamped.setdefault("route", route)
    return stamped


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
    "RUN_CONTEXT_KEYS",
    "SAFE_MESSAGE_LIMIT",
    "SCHEMA_VERSION",
    "ErrorClass",
    "RecoveryKind",
    "error_envelope",
    "error_output_schema",
    "from_not_connected",
    "guard_errors",
    "persist_error_receipt",
    "persist_result_error_evidence",
    "recovery_directive",
    "run_context",
    "sanitize_details",
    "sanitize_message",
    "stamp_tool_identity",
    "trim_diagnostic",
]

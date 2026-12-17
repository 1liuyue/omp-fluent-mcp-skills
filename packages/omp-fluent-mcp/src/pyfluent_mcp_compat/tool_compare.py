"""Case/mesh comparison — sequential owned sessions with cleanup proof."""
from __future__ import annotations

import asyncio
import inspect
import json
from pathlib import Path
from typing import Any, Callable

from ansys.fluent.mcp.solve.backends.pyfluent import PyFluentBackend
from ansys.fluent.mcp.solve.lib.compare_tools import (
    collect_compare_snapshot,
    diff_snapshots,
    format_compare_summary,
)

from .compare import build_compare_plan
from .error_receipt import error_envelope, recovery_directive

_CASE_SUFFIXES = (".cas", ".cas.h5", ".msh", ".msh.h5")


def _validated_case_path(raw: str) -> Path:
    path = Path(raw).expanduser().resolve()
    lower = path.name.lower()
    if not path.is_file():
        raise ValueError(f"file does not exist: {path}")
    if not any(lower.endswith(suffix) for suffix in _CASE_SUFFIXES):
        raise ValueError(f"unsupported Fluent case/mesh suffix: {path.name}")
    return path


def _snapshot_summary(snapshot: dict[str, Any] | None) -> dict[str, Any] | None:
    """Compact, auditable digest of a compare snapshot (no state payload)."""
    if not isinstance(snapshot, dict):
        return None
    global_state = snapshot.get("global") or {}
    named = snapshot.get("named") or {}
    errors = []
    if isinstance(global_state, dict) and global_state.get("_error"):
        errors.append(f"global: {global_state['_error']}")
    if isinstance(named, dict) and named.get("_error"):
        errors.append(f"named: {named['_error']}")
    families = {
        key: len(value)
        for key, value in named.items()
        if isinstance(value, list)
    } if isinstance(named, dict) else {}
    return {
        "global_fields": len(global_state) if isinstance(global_state, dict) else None,
        "named_families": len(families),
        "named_objects": sum(families.values()),
        "collection_errors": errors,
    }


def _cleanup_record(status: str, *, error: str | None = None) -> dict[str, Any]:
    return {
        "method": "disconnect",
        "attempted": status != "not-started",
        "ok": True if status == "confirmed" else (None if status == "not-started" else False),
        "status": status,
        "verified_by": None,
        "error": error,
    }


async def _release_session(
    backend: Any,
    *,
    timeout_s: float = 30.0,
    record: dict[str, Any],
) -> dict[str, Any]:
    """Disconnect one owned session and record whether cleanup is proven.

    A timeout or a failure is never swallowed: the returned record stays
    ``ok=False`` so the caller cannot report ``status="ok"``.
    """
    record["method"] = "disconnect"
    record["timeout_s"] = timeout_s
    record["attempted"] = True
    try:
        await asyncio.wait_for(backend.disconnect(), timeout=timeout_s)
    except asyncio.TimeoutError:
        record.update(
            ok=False,
            status="timeout",
            verified_by=None,
            error=f"disconnect did not finish within {timeout_s:.0f}s",
        )
        return record
    except Exception as exc:  # noqa: BLE001 - the failure is the evidence
        record.update(
            ok=False,
            status="error",
            verified_by=None,
            error=f"{type(exc).__name__}: {exc}",
        )
        return record

    checker = getattr(backend, "is_connected", None)
    if callable(checker):
        try:
            still_connected = checker()
            if inspect.isawaitable(still_connected):
                still_connected = await still_connected
        except Exception as exc:  # noqa: BLE001 - unverified is not cleaned up
            record.update(
                ok=False,
                status="unverified",
                verified_by=None,
                error=f"is_connected() failed after disconnect: {type(exc).__name__}: {exc}",
            )
            return record
        if still_connected:
            record.update(
                ok=False,
                status="still-connected",
                verified_by=None,
                error="disconnect returned but the backend still reports a connection",
            )
            return record
        record.update(ok=True, status="confirmed", verified_by="is_connected=False", error=None)
        return record

    record.update(
        ok=False,
        status="unverified",
        verified_by=None,
        error="no is_connected checker available to confirm exit; cleanup is unproven",
    )
    return record


def _session_record(role: str, path: Path) -> dict[str, Any]:
    return {
        "role": role,
        "path": str(path),
        "launched": False,
        "read_ok": False,
        "error": None,
        "snapshot_summary": None,
        "cleanup": _cleanup_record("not-started"),
    }


async def _snapshot_one(
    role: str,
    path: Path,
    *,
    plan: Any,
    backend_factory: Callable[..., Any],
    disconnect_timeout_s: float = 30.0,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """Run one owned compare session and return ``(snapshot, session_record)``."""
    record = _session_record(role, path)
    backend = backend_factory(label=f"PyFluent (compat-compare:{path.name})")
    try:
        try:
            result = await backend.connect(**plan.launch_kwargs)
        except Exception as exc:  # noqa: BLE001 - surfaced as a structured error
            record["error"] = error_envelope(
                error_code="compare-launch-failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
                path=str(path),
            )
            return None, record
        if getattr(result, "status", None) != "ok":
            record["error"] = error_envelope(
                error_code="compare-launch-failed",
                message=getattr(result, "message", None) or "compare session launch failed",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
                path=str(path),
            )
            return None, record
        record["launched"] = True
        path_for_fluent = str(path).replace("\\", "/")
        args = {"file_name": path_for_fluent, **plan.read_kwargs}
        code = f"session.settings.file.read_case(**{json.dumps(args)})\n"
        try:
            read_result = await backend.run_code(code)
        except Exception as exc:  # noqa: BLE001 - surfaced as a structured error
            record["error"] = error_envelope(
                error_code="compare-read-failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
                path=str(path),
            )
            return None, record
        if getattr(read_result, "error_code", None) or getattr(read_result, "status", None) == "error":
            record["error"] = error_envelope(
                error_code="compare-read-failed",
                message=getattr(read_result, "message", None)
                or getattr(read_result, "stderr", None)
                or "compare read failed",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
                details={
                    "diagnostic": {
                        "stderr": getattr(read_result, "stderr", None) or "",
                        "upstream_error_code": getattr(read_result, "error_code", None),
                    }
                },
                path=str(path),
            )
            return None, record
        record["read_ok"] = True
        try:
            from .tools import collect_compare_snapshot as _collect
            snapshot = await _collect(backend)
        except Exception as exc:  # noqa: BLE001 - surfaced as a structured error
            record["error"] = error_envelope(
                error_code="compare-snapshot-failed",
                message=f"{type(exc).__name__}: {exc}",
                error_class="internal",
                recovery=recovery_directive("retry", retryable=True),
                path=str(path),
            )
            return None, record
        record["snapshot_summary"] = _snapshot_summary(snapshot)
        return snapshot, record
    finally:
        record["cleanup"] = await _release_session(
            backend, timeout_s=disconnect_timeout_s, record=_cleanup_record("unverified")
        )


async def compare_files_sequential(
    *,
    path_a: str,
    path_b: str,
    product_version: str,
    processor_count: int = 1,
    precision: str = "double",
    backend_factory: Callable[..., Any] = PyFluentBackend,
    disconnect_timeout_s: float = 30.0,
) -> dict[str, Any]:
    try:
        first = _validated_case_path(path_a)
        second = _validated_case_path(path_b)
        if first == second:
            raise ValueError("path_a and path_b resolve to the same file")
        plan = build_compare_plan(
            product_version=product_version,
            read_case_parameters={"file_name", "pdf_file_name"},
            processor_count=processor_count,
            precision=precision,
        )
    except ValueError as exc:
        next_step = (
            "pass two distinct existing Fluent case/mesh files and an explicit product_version"
        )
        return error_envelope(
            error_code="invalid-compare-input",
            message=str(exc),
            error_class="precondition",
            recovery=recovery_directive("fix_arguments", hint=next_step),
            next_step=next_step,
        )

    snapshot_a, record_a = await _snapshot_one(
        "a", first, plan=plan, backend_factory=backend_factory,
        disconnect_timeout_s=disconnect_timeout_s,
    )
    if record_a["error"] is not None:
        record_b = _session_record("b", second)
        return {
            "status": "error",
            **record_a["error"],
            "next_step": "fix the reported session error before comparing; session b was not started",
            "sessions": [record_a, record_b],
        }
    snapshot_b, record_b = await _snapshot_one(
        "b", second, plan=plan, backend_factory=backend_factory,
        disconnect_timeout_s=disconnect_timeout_s,
    )
    sessions = [record_a, record_b]
    base = {
        "from": "compare_files",
        "path_a": str(first),
        "path_b": str(second),
        "execution_mode": plan.execution_mode,
        "launch": plan.launch_kwargs,
        "sessions": sessions,
    }
    if record_b["error"] is not None:
        return {
            "status": "error",
            **record_b["error"],
            "next_step": (
                "fix the reported session error before comparing; the session a "
                "snapshot summary is preserved in sessions[]"
            ),
            **base,
        }

    assert snapshot_a is not None and snapshot_b is not None
    diffs = diff_snapshots(snapshot_a, snapshot_b)
    summary = format_compare_summary(diffs, name_a=first.name, name_b=second.name)
    unconfirmed = [
        record for record in sessions if record["cleanup"].get("ok") is not True
    ]
    if unconfirmed:
        next_step = (
            "inspect sessions[].cleanup and confirm the owned Fluent sessions are "
            "gone before re-running; do not accept this comparison until cleanup is proven"
        )
        return error_envelope(
            error_code="compare-cleanup-unconfirmed",
            message=(
                "both cases were read but the owned session cleanup is not proven: "
                + ", ".join(
                    f"session {record['role']}: {record['cleanup']['status']}"
                    for record in unconfirmed
                )
            ),
            error_class="integrity",
            recovery=recovery_directive(
                "rollback", hint=next_step
            ),
            next_step=next_step,
            **base,
            snapshots=[
                record_a["snapshot_summary"],
                record_b["snapshot_summary"],
            ],
            partial_result={
                "diff_count": len(diffs),
                "summary": summary,
                "diffs": diffs,
            },
        )
    return {
        "status": "ok",
        **base,
        "diff_count": len(diffs),
        "summary": summary,
        "diffs": diffs,
    }


async def compare_files_tool(
    backend: Any,
    *,
    path_a: str,
    path_b: str,
    product_version: str,
    processor_count: int = 1,
    precision: str = "double",
) -> dict[str, Any]:
    del backend
    return await compare_files_sequential(
        path_a=path_a,
        path_b=path_b,
        product_version=product_version,
        processor_count=processor_count,
        precision=precision,
    )

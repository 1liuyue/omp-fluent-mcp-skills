"""Shared stdin/stdout JSON marker protocol for standalone MCP child workers."""
from __future__ import annotations

import json
import sys
import traceback
from typing import Any, Callable

MARKER = "@@OMP_MCP_RESULT@@"


def pkg_version(name: str) -> str | None:
    """Return installed distribution version or None if unavailable."""
    try:
        import importlib.metadata as importlib_metadata

        return importlib_metadata.version(name)
    except Exception:  # noqa: BLE001
        return None


def run_worker_main(
    handler: Callable[[dict[str, Any]], dict[str, Any]],
    *,
    error_code: str = "script_failed",
    error_class: str = "internal",
    recovery_kind: str = "none",
    extra_error_fields: dict[str, Any] | None = None,
) -> int:
    """Read JSON params from stdin, run handler, and emit marker-prefixed JSON."""
    try:
        params = json.loads(sys.stdin.read())
        payload = handler(params)
    except Exception:  # noqa: BLE001 - child protocol always emits JSON behind marker
        tb = traceback.format_exc()
        last = tb.strip().splitlines()[-1] if tb.strip() else "worker failed"
        payload = dict(extra_error_fields or {})
        payload["error"] = {
            "code": error_code,
            "message": last,
            "traceback": tb,
            "error_class": error_class,
            "recovery": {"kind": recovery_kind},
        }
    print(MARKER + json.dumps(payload, default=str))
    return 0

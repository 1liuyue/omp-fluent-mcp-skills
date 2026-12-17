"""Bounded host-memory preflight for live field requests.

Fluent materializes the requested field array before the MCP layer can sample
it. A low-memory host can therefore fail inside Fluent even though the tool
returns only a bounded sample. Reject the request before crossing that boundary
when the host free memory is below a declared floor.
"""
from __future__ import annotations

import os
from typing import Any

from .error_receipt import error_envelope, recovery_directive

DEFAULT_MIN_FREE_BYTES = 1 * 1024**3  # 1 GiB
ENV_MIN_FREE = "OMP_PYFLUENT_FIELD_MIN_FREE_BYTES"


def available_memory_bytes() -> int | None:
    """Return host available physical memory, or ``None`` when unavailable."""
    try:
        import psutil

        return int(psutil.virtual_memory().available)
    except Exception:  # noqa: BLE001 - optional dependency
        return None


def _configured_floor() -> int:
    raw = os.getenv(ENV_MIN_FREE, "").strip()
    if not raw:
        return DEFAULT_MIN_FREE_BYTES
    try:
        return max(0, int(raw))
    except ValueError:
        return DEFAULT_MIN_FREE_BYTES


def field_memory_guard() -> dict[str, Any] | None:
    """Return a structured error when the host has too little free memory."""
    available = available_memory_bytes()
    floor = _configured_floor()
    if available is None or available >= floor:
        return None
    next_step = (
        f"free memory or lower {ENV_MIN_FREE} only with a measured headroom; "
        "use a smaller surface/time set, DPF/offline reduction, or write the "
        "field under a validated run directory with run_code"
    )
    return error_envelope(
        error_code="insufficient_memory",
        message=(
            "host available memory is below the field-request floor; "
            "Fluent materializes the full field array before sampling"
        ),
        error_class="unavailable",
        recovery=recovery_directive("retry", retryable=True, hint=next_step),
        available_bytes=available,
        min_free_bytes=floor,
        next_step=next_step,
    )


def is_memory_error(message: str) -> bool:
    """Recognize Fluent/Python out-of-memory signatures."""
    text = str(message).lower()
    return any(
        token in text
        for token in (
            "out of memory",
            "memoryerror",
            "st_malloc",
            "malloc_storage",
            "fatal error",
        )
    )


__all__ = [
    "DEFAULT_MIN_FREE_BYTES",
    "ENV_MIN_FREE",
    "available_memory_bytes",
    "field_memory_guard",
    "is_memory_error",
]

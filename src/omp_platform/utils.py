"""Zero-dependency leaf primitives shared across omp_platform, omp_fluent_mcp, and pyfluent_mcp_compat."""
from __future__ import annotations

import hashlib
import importlib.util
from datetime import datetime, timezone
from pathlib import Path


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 seconds format (e.g. '2026-01-01T00:00:00+00:00')."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def utc_now_z() -> str:
    """Return current UTC timestamp with trailing 'Z' (e.g. '2026-01-01T00:00:00Z')."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    """Stream-compute SHA-256 without loading the whole file into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def probe_module(mod_name: str) -> bool:
    """Return True if an optional Python module spec is importable, else False."""
    try:
        return importlib.util.find_spec(mod_name) is not None
    except (ModuleNotFoundError, ValueError):
        return False


def probe_module_status(mod_name: str) -> str:
    """Return 'available' or 'unavailable' for an optional Python module."""
    return "available" if probe_module(mod_name) else "unavailable"

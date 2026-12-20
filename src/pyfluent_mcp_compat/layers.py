"""Per-(session_id, run_id) layer enforcement: read-only open everywhere, writes strictly gated."""
from __future__ import annotations

from typing import Any

from omp_platform.store import RunStore

from .catalog import CATALOG_BY_NAME, VALID_LAYERS


def check_layer_access(
    *,
    tool_name: str,
    session_id: str,
    store: RunStore | None,
) -> dict[str, Any] | None:
    """Return a structured ``layer_blocked`` envelope if blocked, else ``None``."""
    spec = CATALOG_BY_NAME.get(tool_name)
    if spec is None:
        return {"status": "error", "error_code": "unknown_tool", "message": f"Unknown tool: {tool_name}"}

    # Read-only tools [R] and session-control tools [C] are never blocked by active layer
    if spec.read_only_hint or spec.access == "C":
        return None

    # Bootstrapping a brand-new run before state.db exists
    if tool_name == "create_run":
        return None

    if store is None:
        return {
            "status": "error",
            "error_code": "run_required",
            "message": f"Tool {tool_name!r} requires an initialized run_dir.",
        }

    active = store.get_session_layer(session_id)
    allowed = spec.allowed_layers or (spec.layer, "all")
    if active not in allowed:
        return {
            "status": "error",
            "error_code": "layer_blocked",
            "message": f"Tool {tool_name!r} is not allowed in active layer {active!r}.",
            "session_id": session_id,
            "active_layer": active,
            "suggested_layer": spec.layer,
            "allowed_layers": list(allowed),
        }
    return None


def validate_layer_name(layer: str) -> str:
    cleaned = str(layer).strip().lower()
    if cleaned not in VALID_LAYERS:
        raise ValueError(f"Invalid layer {layer!r}; expected one of {VALID_LAYERS}")
    return cleaned

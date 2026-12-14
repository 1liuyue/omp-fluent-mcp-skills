"""Centralized quarantine for all private upstream hooks in ansys-fluent-mcp / ansys-fluent-core.

Keeping every private attribute access in this single module means upstream
releases (e.g. ansys-fluent-mcp 0.12+ or PyFluent 0.46+) only require updating
one audited bridge instead of hunting across server/backend/catalog/upstream.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)


def verify_upstream_contracts() -> dict[str, Any]:
    """Check whether expected upstream private hooks are present in this env."""
    checks: dict[str, bool] = {}
    errors: list[str] = []

    try:
        from ansys.fluent.mcp.common.base import FluentLeafMCP

        checks["FluentLeafMCP._register_tools"] = callable(
            getattr(FluentLeafMCP, "_register_tools", None)
        )
        checks["FluentLeafMCP._register_domain_tools"] = callable(
            getattr(FluentLeafMCP, "_register_domain_tools", None)
        )
    except Exception as exc:  # noqa: BLE001
        checks["FluentLeafMCP"] = False
        errors.append(f"FluentLeafMCP import failed: {exc}")

    try:
        from ansys.fluent.mcp.solve.catalog import help as mcp_help

        checks["mcp_help._resolve_settings_file"] = callable(
            getattr(mcp_help, "_resolve_settings_file", None)
        )
        checks["mcp_help.cache_dir"] = callable(getattr(mcp_help, "cache_dir", None))
        checks["mcp_help._default_map"] = hasattr(mcp_help, "_default_map")
    except Exception as exc:  # noqa: BLE001
        checks["mcp_help"] = False
        errors.append(f"mcp_help import failed: {exc}")

    try:
        from ansys.fluent.mcp.solve.backends.pyfluent import PyFluentBackend

        for attr in ("_lock", "_thread_lock", "_solver", "_session_kind"):
            # Some attributes are instance-initialized in __init__; check source/annotations or class.
            checks[f"PyFluentBackend.{attr}"] = (
                hasattr(PyFluentBackend, attr) or attr in getattr(PyFluentBackend, "__annotations__", {})
            )
    except Exception as exc:  # noqa: BLE001
        checks["PyFluentBackend"] = False
        errors.append(f"PyFluentBackend import failed: {exc}")

    try:
        from ansys.fluent.core.resilient.engine.attach import enable_resilient_mode

        checks["resilient.enable_resilient_mode"] = callable(enable_resilient_mode)
    except Exception as exc:  # noqa: BLE001
        checks["resilient.enable_resilient_mode"] = False
        errors.append(f"resilient attach import failed: {exc}")

    return {
        "ok": not errors and all(
            v for k, v in checks.items() if not k.startswith("PyFluentBackend.")
        ),
        "checks": checks,
        "errors": errors,
    }


def register_leaf_tools(leaf: Any, domain_tools: list[Any]) -> None:
    """Register base leaf tools and domain tools via official private hooks."""
    from ansys.fluent.mcp.common.base import FluentLeafMCP

    FluentLeafMCP._register_tools(leaf)
    leaf._register_domain_tools(domain_tools)


def install_leaf_error_guard(guard: Any) -> None:
    """Install the canonical receipt guard for upstream-registered leaf tools."""
    from ansys.fluent.mcp.common import base as base_module

    if getattr(base_module, "typed_guard", None) is not guard:
        base_module.typed_guard = guard


def wrap_backend_lock(backend: Any, guard_fn: Callable[[Any], Any]) -> None:
    """Wrap ``backend._lock`` with an operation lifecycle guard."""
    backend._lock = guard_fn(backend._lock)


def get_backend_solver(backend: Any) -> Any:
    """Return the active PyFluent solver/meshing object on ``backend``."""
    return getattr(backend, "_solver", None)


def set_backend_solver(
    backend: Any,
    solver: Any,
    *,
    session_kind: str | None = None,
    endpoint: Any | None = None,
) -> None:
    """Atomically update ``backend._solver`` (and optional kind/endpoint)."""
    thread_lock = getattr(backend, "_thread_lock", None)
    if thread_lock is not None:
        with thread_lock:
            backend._solver = solver
            if session_kind is not None:
                backend._session_kind = session_kind
            if endpoint is not None:
                backend.endpoint = endpoint
    else:
        backend._solver = solver
        if session_kind is not None:
            backend._session_kind = session_kind
        if endpoint is not None:
            backend.endpoint = endpoint


def is_solver_detached(backend: Any) -> bool:
    """Return True when ``backend._solver`` lost its gRPC connection handle."""
    solver = get_backend_solver(backend)
    return (
        solver is not None
        and getattr(solver, "_fluent_connection", "missing") is None
        and not backend.is_connected()
    )


def arm_solver_adoption_hook(
    backend: Any,
    solver: Any,
    session_endpoint_fn: Callable[[Any], Any],
) -> bool:
    """Wrap ``solver.switch_to_solver`` so backend adopts the returned solver handle."""
    current = getattr(solver, "switch_to_solver", None)
    if not callable(current) or getattr(current, "_compat_wrapped", False):
        return True

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        new_solver = current(*args, **kwargs)
        if new_solver is not None and new_solver is not solver:
            thread_lock = getattr(backend, "_thread_lock", None)
            if thread_lock is not None:
                with thread_lock:
                    active = getattr(backend, "_solver", None)
                    if active is solver or getattr(active, "_fluent_connection", None) is None:
                        backend._solver = new_solver
                        backend._session_kind = "solver_session"
                        if ep := session_endpoint_fn(new_solver):
                            backend.endpoint = ep
            else:
                backend._solver = new_solver
                backend._session_kind = "solver_session"
                if ep := session_endpoint_fn(new_solver):
                    backend.endpoint = ep
        return new_solver

    wrapped._compat_wrapped = True  # type: ignore[attr-defined]
    try:
        setattr(solver, "switch_to_solver", wrapped)
    except Exception:  # noqa: BLE001
        logger.debug("could not wrap switch_to_solver", exc_info=True)
        return False
    return True


def install_help_resolver_and_cache(
    resolver_fn: Callable[[], Path],
    cache_dir_fn: Callable[[], Path] | None = None,
) -> bool:
    """Patch ``ansys.fluent.mcp.solve.catalog.help`` resolver and writable cache dir."""
    try:
        from ansys.fluent.mcp.solve.catalog import help as mcp_help
    except Exception:  # noqa: BLE001 - optional upstream import
        return False

    current = getattr(mcp_help, "_resolve_settings_file", None)
    if not getattr(current, "_compat_patched", False):
        resolver_fn._compat_patched = True  # type: ignore[attr-defined]
        mcp_help._resolve_settings_file = resolver_fn

    if cache_dir_fn is not None:
        current_cache = getattr(mcp_help, "cache_dir", None)
        if not getattr(current_cache, "_compat_patched", False):
            cache_dir_fn._compat_patched = True  # type: ignore[attr-defined]
            mcp_help.cache_dir = cache_dir_fn

    if getattr(mcp_help, "_default_map", None) == {}:
        mcp_help._default_map = None
    return True


def set_backend_tool_inventory(backend: Any, inventory: list[Any]) -> None:
    """Attach advertised capability inventory to a backend instance."""
    backend._tool_inventory = inventory


def attach_resilient_mode(
    solver: Any,
    config: Any,
    *,
    journal_complete: bool = False,
) -> Any:
    """Attach resilient mode to an active solver via quarantined upstream hook."""
    from ansys.fluent.core.resilient.engine.attach import enable_resilient_mode
    from ansys.fluent.core.resilient.fluent_adapter import FluentAdapter

    kwargs: dict[str, Any] = {"adapter": FluentAdapter()}
    try:
        import inspect

        if "journal_complete" in inspect.signature(enable_resilient_mode).parameters:
            kwargs["journal_complete"] = bool(journal_complete)
    except Exception:  # noqa: BLE001
        pass
    enable_resilient_mode(solver, config, **kwargs)
    return getattr(solver, "resilient", None)


def get_connection_diagnostics(solver: Any) -> dict[str, Any]:
    """Return sanitized connection diagnostics (PIDs, cwd, ErrorState) without secrets."""
    diag: dict[str, Any] = {}
    conn = getattr(solver, "_fluent_connection", None)
    if conn is not None:
        err_state = getattr(conn, "_error_state", None)
        if err_state is not None:
            name = getattr(err_state, "name", None)
            details = getattr(err_state, "details", None)
            if name or details:
                diag["error_state"] = {"name": name, "details": details}
    props = getattr(solver, "connection_properties", None)
    if props is not None:
        safe_props: dict[str, Any] = {}
        # Explicitly allowlist non-secret fields; NEVER expose password or token!
        for attr in ("cortex_pid", "fluent_host_pid", "cortex_pwd", "inside_container"):
            val = getattr(props, attr, None)
            if val is not None:
                safe_props[attr] = val
        if safe_props:
            diag["connection_properties"] = safe_props
    return diag


def register_connection_finalizer(solver: Any, callback: Callable[[], None]) -> bool:
    """Register a cleanup callback on FluentConnection when supported."""
    conn = getattr(solver, "_fluent_connection", None)
    reg = getattr(conn, "register_finalizer_cb", None)
    if not callable(reg):
        return False
    try:
        reg(callback, at_start=True)
        return True
    except Exception:  # noqa: BLE001
        logger.debug("register_finalizer_cb failed", exc_info=True)
        return False

"""Adapter for the pinned official MCP leaf and backend lifecycle hooks."""
from __future__ import annotations

import functools
import logging
from typing import Any

from ansys.fluent.mcp.common.base import FluentLeafMCP
from ansys.fluent.mcp.common.domain_tools import DomainTool
from ansys.fluent.mcp.solve.backends.session_lifecycle import session_endpoint
from ansys.fluent.mcp.solve.lib.domain_tools import get_solve_domain_tools

from ._helpers import busy_from_exception

_COMMAND_KINDS = frozenset({"command", "action"})
_TEMPLATE_KINDS = frozenset(
    {"namedobject", "named_object", "namedobjectcontainer", "named_object_container", "listobject", "list_object"}
)

_EMPTY_FIELD_NOTE = (
    "no field info available (data may not be loaded). "
    "An empty field list is not a value of zero and does not authorize "
    "initialization, iteration, or a contour. Record the field as absent "
    "until data is loaded."
)


def rewrite_empty_field_note(payload: Any) -> Any:
    """Replace the upstream instruction to initialize when no fields are listed."""
    if not isinstance(payload, dict):
        return payload
    note = payload.get("note")
    if not isinstance(note, str):
        return payload
    lowered = note.lower()
    if "hybrid_initialize" in lowered or "not a blocker" in lowered:
        return {**payload, "note": _EMPTY_FIELD_NOTE}
    return payload


def _wrap_list_fields(tool: DomainTool) -> DomainTool:
    """Stop an empty field list from authorizing initialization or a contour."""
    inner = tool.handler

    @functools.wraps(inner)
    async def wrapped(backend: Any, *, scope: str = "any") -> Any:
        return rewrite_empty_field_note(await inner(backend, scope=scope))

    return DomainTool(
        spec=tool.spec,
        handler=wrapped,
        requires_live_session=tool.requires_live_session,
    )



def _wrap_describe_path(tool: DomainTool) -> DomainTool:
    """Fix upstream case-sensitivity bug (D3) where lowercase ``kind='command'`` skips ``get_command_arguments``."""
    inner = tool.handler

    @functools.wraps(inner)
    async def wrapped(
        backend: Any,
        *,
        paths: list[str],
        include_template: bool = True,
        include_command_arguments: bool = True,
    ) -> dict[str, Any]:
        payload = await inner(
            backend,
            paths=paths,
            include_template=include_template,
            include_command_arguments=include_command_arguments,
        )
        if not isinstance(payload, dict) or payload.get("status") != "ok":
            return payload
        results = payload.get("results")
        if not isinstance(results, dict):
            return payload

        enriched_results: dict[str, Any] = {}
        for path, raw_entry in results.items():
            if not isinstance(raw_entry, dict):
                enriched_results[path] = raw_entry
                continue
            entry = dict(raw_entry)
            kind_norm = str(entry.get("kind") or "").strip().lower()
            exists = entry.get("exists")
            if (
                include_command_arguments
                and exists is True
                and kind_norm in _COMMAND_KINDS
                and entry.get("command_arguments") is None
            ):
                getter = getattr(backend, "get_command_arguments", None)
                if callable(getter):
                    try:
                        args = await getter(path)
                        if isinstance(args, dict):
                            entry["command_arguments"] = args
                            entry["command_arguments_source"] = "compat_get_command_arguments"
                    except Exception as exc:  # noqa: BLE001 - fail-soft per path
                        if busy_from_exception(exc) is not None:
                            raise
                        entry["command_arguments_error"] = f"{type(exc).__name__}: {exc}"
            if (
                include_template
                and exists is True
                and kind_norm in _TEMPLATE_KINDS
                and entry.get("template") is None
            ):
                getter = getattr(backend, "describe_named_object_template", None)
                if callable(getter):
                    try:
                        tmpl = await getter(path)
                        if isinstance(tmpl, dict):
                            entry["template"] = tmpl
                            entry["template_source"] = "compat_describe_named_object_template"
                    except Exception as exc:  # noqa: BLE001 - fail-soft per path
                        if busy_from_exception(exc) is not None:
                            raise
                        entry["template_error"] = f"{type(exc).__name__}: {exc}"
            enriched_results[path] = entry
        return {**payload, "results": enriched_results}

    return DomainTool(
        spec=tool.spec,
        handler=wrapped,
        requires_live_session=tool.requires_live_session,
    )


def register_solve_tools(leaf: Any, companions: list) -> None:
    FluentLeafMCP._register_tools(leaf)
    official = []
    for tool in get_solve_domain_tools():
        if tool.spec.name == "compare_files":
            continue
        if tool.spec.name == "describe_path":
            official.append(_wrap_describe_path(tool))
        elif tool.spec.name == "list_fields":
            official.append(_wrap_list_fields(tool))
        else:
            official.append(tool)
    leaf._register_domain_tools([*official, *companions])


def attach_operation_guard(backend: Any, lifecycle: Any) -> None:
    backend._lock = lifecycle.guarded_lock(backend._lock)


def is_detached(backend: Any) -> bool:
    solver = backend._solver
    return solver is not None and getattr(solver, "_fluent_connection", "missing") is None and not backend.is_connected()


def arm_solver_adoption(backend: Any, solver: Any) -> bool:
    current = getattr(solver, "switch_to_solver", None)
    if not callable(current) or getattr(current, "_compat_wrapped", False):
        return True

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        new = current(*args, **kwargs)
        if new is not None and new is not solver:
            with backend._thread_lock:
                active = backend._solver
                if active is solver or getattr(active, "_fluent_connection", None) is None:
                    backend._solver = new
                    backend._session_kind = "solver_session"
                    if endpoint := session_endpoint(new):
                        backend.endpoint = endpoint
        return new

    wrapped._compat_wrapped = True  # type: ignore[attr-defined]
    try:
        setattr(solver, "switch_to_solver", wrapped)
    except Exception:
        logging.getLogger(__name__).debug("could not wrap switch_to_solver", exc_info=True)
        return False
    return True

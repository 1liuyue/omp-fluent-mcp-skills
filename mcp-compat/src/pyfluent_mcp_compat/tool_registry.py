"""Single source of truth for the MCP tool surface of this leaf.

:mod:`._tool_catalog` holds the pure metadata rows; this module projects them
into the frozen :class:`ToolSpecEntry` view and into every derived table the
leaf publishes:

* ``tools.py``               -> :func:`companion_specs` (bound handler + description)
* ``annotations.py``         -> :func:`companion_tool_annotations`, :func:`server_tool_annotations`
* ``tool_workflow.py``       -> :func:`workflow_phases`, :func:`mutating_solver_tools`
* ``toolkit_server.py``      -> :func:`toolkit_exposed_names`

Nothing here may import ``ansys.fluent.core``, ``ansys-fluent-mcp`` or a tool
handler module at import time: handlers are named by ``handler_ref`` in the
catalog and bound on demand, so importing this module (and therefore
``annotations.py`` / ``tool_workflow.py``) stays cheap and Fluent-free.
"""
from __future__ import annotations

import functools
import importlib
import inspect
from enum import Enum
from pathlib import Path
import sys
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any, Callable

from ._tool_catalog import (
    ANNOTATION_PROFILES,
    BINDING_FACTORY,
    BINDING_HANDLER,
    CATALOG,
    CATALOG_BY_NAME,
    KIND_COMPANION,
    KIND_OVERRIDE,
    KIND_SERVER,
    KIND_TOOLKIT,
    KIND_UPSTREAM,
    PHASES,
    TOOL_STEPS,
    ToolCatalogEntry,
)

_ROOT = Path(__file__).resolve().parents[3]
_SKILL_SCRIPTS = _ROOT / ".omp" / "skills" / "fluent-sim-flow" / "scripts"
if str(_SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SKILL_SCRIPTS))
from gate_table import default_contract as _default_contract  # noqa: E402

Handler = Callable[..., Any]


class BindingKind(str, Enum):
    """How a catalog row yields its canonical callable."""

    HANDLER = BINDING_HANDLER
    FACTORY = BINDING_FACTORY


class InvocationMode(str, Enum):
    """How a bound handler receives its non-wire dependencies.

    ``BACKEND_INJECTED`` handlers take the live leaf backend as their leading
    positional argument (the upstream ``DomainTool`` contract).
    ``STANDALONE`` handlers take only ordinary wire parameters — notably the
    run-context tools whose first parameter is ``run_dir`` / ``runs_dir`` — so
    no backend may be injected into them. ``SERVER_FACTORY`` tools are built by
    a registration closure on ``server.py`` and never go through ``DomainTool``.
    """

    BACKEND_INJECTED = "backend-injected"
    STANDALONE = "standalone"
    SERVER_FACTORY = "server-factory"


_BACKEND_PARAM = "backend"


@dataclass(frozen=True)
class ToolSpecEntry:
    """One tool as this leaf sees it: metadata plus its (lazily) bound handler."""

    name: str
    description: str
    handler: Handler | None
    requires_live_session: bool
    annotation_profile: dict[str, bool] | None
    side_effects: tuple[str, ...]
    phases: tuple[str, ...]
    mutating: bool
    toolkit_exposed: bool
    invocation_mode: InvocationMode = InvocationMode.BACKEND_INJECTED
    kind: str = KIND_COMPANION
    binding_kind: BindingKind = BindingKind.HANDLER
    override_of: str | None = None


def catalog_entries(kind: str | None = None) -> tuple[ToolCatalogEntry, ...]:
    """Return catalog rows, optionally restricted to one entry ``kind``."""
    if kind is None:
        return CATALOG
    return tuple(entry for entry in CATALOG if entry.kind == kind)


def catalog_entry(name: str) -> ToolCatalogEntry | None:
    """Return the catalog row for ``name``, or ``None`` when unowned."""
    return CATALOG_BY_NAME.get(name)


def names(kind: str | None = None) -> tuple[str, ...]:
    """Return tool names in catalog order, optionally restricted to one ``kind``."""
    return tuple(entry.name for entry in catalog_entries(kind))


def companion_names() -> tuple[str, ...]:
    return names(KIND_COMPANION)


def server_names() -> tuple[str, ...]:
    return names(KIND_SERVER)


def toolkit_exposed_names() -> frozenset[str]:
    """Names the zero-Fluent ``omp-cfd-toolkit-mcp`` server must expose."""
    return frozenset(entry.name for entry in CATALOG if entry.toolkit_exposed)


def annotation_profile_for(name: str) -> dict[str, bool] | None:
    """Return a copy of the hint profile for ``name``, or ``None`` when unowned."""
    entry = CATALOG_BY_NAME.get(name)
    if entry is None or entry.annotation_profile is None:
        return None
    return dict(ANNOTATION_PROFILES[entry.annotation_profile])


def _annotation_map(kind: str) -> dict[str, dict[str, bool]]:
    return {
        entry.name: ANNOTATION_PROFILES[entry.annotation_profile]
        for entry in catalog_entries(kind)
        if entry.annotation_profile is not None
    }


def companion_tool_annotations() -> dict[str, dict[str, bool]]:
    """Behavior hints for every companion tool this leaf registers."""
    return _annotation_map(KIND_COMPANION)


def server_tool_annotations() -> dict[str, dict[str, bool]]:
    """Behavior hints for the tools ``server.py`` registers itself."""
    return _annotation_map(KIND_SERVER)


def annotations_for(name: str | None) -> dict[str, bool] | None:
    """Return a copy of the hint profile for a companion or server tool."""
    if not name:
        return None
    return annotation_profile_for(name)


def side_effects_for(name: str) -> tuple[str, ...]:
    """Return the declared observable side effects of ``name``."""
    entry = CATALOG_BY_NAME[name]
    return entry.side_effects


def companion_side_effects() -> dict[str, tuple[str, ...]]:
    """Declared side effects of every companion tool, keyed by tool name."""
    return {entry.name: entry.side_effects for entry in catalog_entries(KIND_COMPANION)}


def projected_phases(name: str, fallback: tuple[str, ...]) -> tuple[str, ...]:
    """Project one tool's phases from its mapped Workflow Step contract."""
    steps = TOOL_STEPS.get(name)
    if not steps:
        return fallback
    contract = _default_contract()
    unknown = set(steps) - set(contract.steps)
    if unknown:
        raise ValueError(f"tool {name!r} maps to unknown workflow steps: {sorted(unknown)}")
    phases = tuple(dict.fromkeys(phase for step in steps for phase in contract.steps[step].tool_phases))
    if name in CATALOG_BY_NAME and CATALOG_BY_NAME[name].mutating:
        phases = tuple(phase for phase in phases if phase in {"mesh", "solve"})
    return phases

def workflow_phases() -> dict[str, set[str] | None]:
    """Phase allowlists projected from the Workflow Step contract."""
    phases: dict[str, set[str] | None] = {"all": None}
    for phase in PHASES:
        phases[phase] = {entry.name for entry in CATALOG if phase in projected_phases(entry.name, entry.phases)}
    return phases


def mutating_solver_tools() -> frozenset[str]:
    """Tools hidden from the read-only ``frame`` / ``post`` / ``audit`` phases."""
    return frozenset(entry.name for entry in CATALOG if entry.mutating)


def _canonical_handler(handler: Handler) -> Handler:
    """Unwrap decorator chains so annotations resolve in the author's module."""
    while getattr(handler, "__wrapped__", None) is not None:
        handler = handler.__wrapped__
    return handler


def _first_positional_name(name: str, handler: Handler, *, required: bool = True) -> str | None:
    """Return a bound handler's leading positional parameter, or fail closed."""
    if not callable(handler):
        raise TypeError(f"tool {name!r}: handler is not callable")
    try:
        params = inspect.signature(_canonical_handler(handler)).parameters.values()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"tool {name!r}: cannot inspect handler signature: {exc}") from exc
    for param in params:
        if param.kind in (param.POSITIONAL_ONLY, param.POSITIONAL_OR_KEYWORD):
            return param.name
    if required:
        raise ValueError(
            f"tool {name!r}: handler has no leading positional parameter "
            f"(required to declare its invocation mode)"
        )
    return None


def invocation_mode_for_handler(name: str, handler: Handler) -> InvocationMode:
    """Derive the invocation mode from how the canonical handler is written.

    A leading ``backend`` parameter is the upstream ``DomainTool`` contract.
    Every other leading parameter is an ordinary wire parameter — including
    the run-context tools whose first parameter is ``run_dir`` / ``runs_dir`` —
    and therefore must be bound in ``STANDALONE`` mode.
    """
    first = _first_positional_name(name, handler, required=False)
    if first == _BACKEND_PARAM:
        return InvocationMode.BACKEND_INJECTED
    return InvocationMode.STANDALONE


def validate_binding(name: str, handler: Handler, mode: InvocationMode) -> str:
    """Fail closed with a tool-named error when a handler contradicts its mode.

    Returns the leading positional parameter name on success.
    """
    if not isinstance(mode, InvocationMode):
        raise ValueError(f"tool {name!r}: unknown invocation mode {mode!r}")
    required = mode is not InvocationMode.STANDALONE
    first = _first_positional_name(name, handler, required=required)
    if mode is InvocationMode.BACKEND_INJECTED and first != _BACKEND_PARAM:
        raise ValueError(
            f"tool {name!r}: backend-injected binding requires a leading "
            f"'{_BACKEND_PARAM}' parameter, got {first!r}"
        )
    if mode is InvocationMode.STANDALONE and first == _BACKEND_PARAM:
        raise ValueError(
            f"tool {name!r}: standalone binding must not inject a backend "
            f"into its leading '{_BACKEND_PARAM}' parameter"
        )
    if mode is InvocationMode.SERVER_FACTORY:
        raise ValueError(
            f"tool {name!r}: server-factory bindings are registered by server.py, "
            f"not bound through the domain-tool registry"
        )
    return first


def _import_handler_ref(handler_ref: str, *, tool: str) -> Handler:
    label = f"tool {tool!r}"
    module_name, separator, attribute = handler_ref.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError(f"{label}: malformed handler_ref {handler_ref!r}")
    try:
        if module_name.startswith("omp_platform"):
            module = importlib.import_module(module_name)
        else:
            module = importlib.import_module(f".{module_name}", __package__)
    except ImportError as exc:
        raise ImportError(
            f"{label}: cannot import module for handler_ref {handler_ref!r}: {exc}"
        ) from exc
    try:
        return getattr(module, attribute)
    except AttributeError as exc:
        raise AttributeError(
            f"{label}: handler_ref {handler_ref!r} is missing attribute {attribute!r}"
        ) from exc


def _binding_kind(entry: ToolCatalogEntry) -> BindingKind:
    try:
        return BindingKind(entry.binding_kind)
    except ValueError as exc:
        raise ValueError(
            f"tool {entry.name!r}: unknown binding kind {entry.binding_kind!r}"
        ) from exc


def validate_catalog_bindings() -> None:
    """Fail closed before any surface registers a malformed owned binding."""
    local_kinds = (KIND_COMPANION, KIND_SERVER, KIND_OVERRIDE, KIND_TOOLKIT)
    for entry in CATALOG:
        expected = (
            BindingKind.FACTORY
            if entry.kind in (KIND_SERVER, KIND_OVERRIDE)
            else BindingKind.HANDLER
        )
        actual = _binding_kind(entry)
        if entry.kind in local_kinds and actual is not expected:
            raise ValueError(
                f"tool {entry.name!r}: binding kind {actual.value!r} does not match "
                f"catalog kind {entry.kind!r} (expected {expected.value!r})"
            )
        if entry.kind in local_kinds and not entry.handler_ref:
            raise LookupError(
                f"tool {entry.name!r}: missing {actual.value} binding in the catalog"
            )
        if entry.kind in local_kinds and not entry.description.strip():
            raise ValueError(f"tool {entry.name!r}: catalog description is empty")
        if entry.kind == KIND_UPSTREAM and entry.handler_ref and actual is BindingKind.FACTORY:
            raise ValueError(
                f"tool {entry.name!r}: an upstream row cannot declare a factory binding"
            )
        if entry.override_of and entry.override_of != entry.name:
            raise ValueError(
                f"tool {entry.name!r}: override_of {entry.override_of!r} must name the tool itself"
            )


def resolve_handler(name: str) -> Handler:
    """Bind the direct callable named by the catalog row for ``name``."""
    entry = CATALOG_BY_NAME.get(name)
    if entry is None:
        raise KeyError(f"tool {name!r} is not in the catalog")
    if _binding_kind(entry) is BindingKind.FACTORY:
        raise ValueError(
            f"tool {name!r} uses a factory binding; bind it with bind_factory()"
        )
    if not entry.handler_ref:
        raise LookupError(f"tool {name!r} has no handler in this leaf ({entry.kind})")
    handler = _import_handler_ref(entry.handler_ref, tool=name)
    validate_surface_handler(name, handler, "catalog")
    return handler


def _public_parameters(name: str, handler: Handler, surface: str) -> list[inspect.Parameter]:
    """Return wire parameters, failing closed on signatures FastMCP cannot host."""
    try:
        params = list(inspect.signature(_canonical_handler(handler)).parameters.values())
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"tool {name!r}: signature mismatch for {surface} binding: {exc}"
        ) from exc
    for param in params:
        if param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD, param.POSITIONAL_ONLY):
            raise ValueError(
                f"tool {name!r}: signature mismatch for {surface} binding: "
                f"parameter {param.name!r} has unsupported kind {param.kind.name}"
            )
        if param.annotation is inspect.Parameter.empty:
            raise ValueError(
                f"tool {name!r}: signature mismatch for {surface} binding: "
                f"parameter {param.name!r} is missing a type annotation"
            )
    return params


def validate_surface_handler(name: str, handler: Handler, surface: str) -> InvocationMode:
    """Validate that a callable can be exposed as a tool on ``surface``."""
    mode = invocation_mode_for_handler(name, handler)
    validate_binding(name, handler, mode)
    _public_parameters(name, handler, surface)
    return mode


def validate_factory_handler(name: str, handler: Handler) -> None:
    """Validate the callable a server factory produced for its wire surface."""
    if not callable(handler):
        raise TypeError(f"tool {name!r}: factory binding did not return a callable")
    params = _public_parameters(name, handler, "server-factory")
    if params and params[0].name == _BACKEND_PARAM:
        raise ValueError(
            f"tool {name!r}: signature mismatch for server-factory binding: "
            f"server-bound handler must not take a leading backend"
        )


def bind_factory(name: str, server: Any) -> tuple[ToolSpecEntry, Handler]:
    """Resolve a factory binding and bind it to ``server`` with tool-named errors."""
    entry = CATALOG_BY_NAME.get(name)
    if entry is None:
        raise KeyError(f"tool {name!r} is not in the catalog")
    if entry.kind not in (KIND_SERVER, KIND_OVERRIDE):
        raise ValueError(f"tool {name!r} is not a server factory binding")
    if _binding_kind(entry) is not BindingKind.FACTORY:
        raise ValueError(f"tool {name!r}: binding is not a factory")
    factory = _import_handler_ref(entry.handler_ref, tool=name)
    if not callable(factory):
        raise TypeError(f"tool {name!r}: factory binding is not callable")
    try:
        handler = factory(server)
    except Exception as exc:  # noqa: BLE001 - report the owning tool, then re-raise
        if name in str(exc):
            raise
        raise RuntimeError(f"tool {name!r}: factory binding failed: {exc}") from exc
    validate_factory_handler(name, handler)
    return replace(_spec_from_catalog(entry), handler=handler), handler


def toolkit_specs(expected: Iterable[str] | None = None) -> tuple[ToolSpecEntry, ...]:
    """Bind only the zero-Fluent toolkit surface, failing closed on drift."""
    validate_catalog_bindings()
    declared = tuple(expected) if expected is not None else tuple(toolkit_exposed_names())
    seen: set[str] = set()
    for name in declared:
        if name in seen:
            raise ValueError(f"tool {name!r}: duplicate toolkit binding")
        seen.add(name)
        if name not in CATALOG_BY_NAME or not CATALOG_BY_NAME[name].toolkit_exposed:
            raise LookupError(f"tool {name!r}: declared toolkit tool is missing or uncatalogued")
    specs: list[ToolSpecEntry] = []
    for entry in CATALOG:
        if entry.name not in seen:
            continue
        spec = _spec_from_catalog(entry)
        if spec.binding_kind is not BindingKind.HANDLER:
            raise ValueError(
                f"tool {entry.name!r}: toolkit bindings must be direct callables"
            )
        if entry.requires_live_session:
            raise ValueError(
                f"tool {entry.name!r}: a toolkit binding cannot require a live session"
            )
        handler = resolve_handler(entry.name)
        mode = validate_surface_handler(entry.name, handler, "toolkit")
        specs.append(replace(spec, handler=handler, invocation_mode=mode))
    if len(specs) != len(declared):
        missing = sorted(seen - {spec.name for spec in specs})
        raise LookupError(f"tool {missing[0]!r}: declared toolkit tool has no catalog row")
    return tuple(specs)


def local_overrides() -> tuple[tuple[str, str, str], ...]:
    """Explicit provenance for every local override of an upstream tool."""
    return tuple(
        (entry.name, entry.override_of or entry.name, entry.kind)
        for entry in CATALOG
        if entry.override_of is not None
    )


def offline_tool_names() -> frozenset[str]:
    """Tools whose binding declares no live-session dependency."""
    return frozenset(
        entry.name
        for entry in CATALOG
        if entry.kind in (KIND_COMPANION, KIND_SERVER, KIND_OVERRIDE, KIND_TOOLKIT)
        and not entry.requires_live_session
    )


def _spec_from_catalog(entry: ToolCatalogEntry) -> ToolSpecEntry:
    return ToolSpecEntry(
        name=entry.name,
        description=entry.description,
        handler=None,
        requires_live_session=entry.requires_live_session,
        annotation_profile=(
            dict(ANNOTATION_PROFILES[entry.annotation_profile])
            if entry.annotation_profile is not None
            else None
        ),
        side_effects=entry.side_effects,
        phases=projected_phases(entry.name, entry.phases),
        mutating=entry.mutating,
        toolkit_exposed=entry.toolkit_exposed,
        invocation_mode=(
            InvocationMode.SERVER_FACTORY
            if entry.kind in (KIND_SERVER, KIND_OVERRIDE)
            else InvocationMode.BACKEND_INJECTED
        ),
        kind=entry.kind,
        binding_kind=_binding_kind(entry),
        override_of=entry.override_of,
    )


@functools.lru_cache(maxsize=1)
def companion_specs() -> tuple[ToolSpecEntry, ...]:
    """Companion tool specs in registration order, with handlers bound."""
    specs: list[ToolSpecEntry] = []
    for entry in catalog_entries(KIND_COMPANION):
        handler = resolve_handler(entry.name)
        mode = invocation_mode_for_handler(entry.name, handler)
        specs.append(
            replace(
                _spec_from_catalog(entry),
                handler=handler,
                invocation_mode=mode,
            )
        )
    return tuple(specs)


def tool_specs() -> tuple[ToolSpecEntry, ...]:
    """Every catalog row as a :class:`ToolSpecEntry` (handlers bound where owned).

    Server, toolkit and upstream rows keep ``handler=None``: their handlers are
    registered by ``server.py`` / ``toolkit_server.py`` / the installed
    ``ansys-fluent-mcp`` leaf, and resolving them here would drag those imports
    into every consumer of this module.
    """
    bound = {spec.name: spec.handler for spec in companion_specs()}
    return tuple(
        replace(_spec_from_catalog(entry), handler=bound.get(entry.name))
        for entry in CATALOG
    )


def spec_for(name: str) -> ToolSpecEntry:
    """Return the spec for one tool name."""
    for spec in tool_specs():
        if spec.name == name:
            return spec
    raise KeyError(name)


__all__ = [
    "BindingKind",
    "InvocationMode",
    "ToolSpecEntry",
    "annotations_for",
    "bind_factory",
    "catalog_entries",
    "catalog_entry",
    "companion_names",
    "companion_side_effects",
    "companion_specs",
    "companion_tool_annotations",
    "invocation_mode_for_handler",
    "local_overrides",
    "mutating_solver_tools",
    "names",
    "offline_tool_names",
    "projected_phases",
    "resolve_handler",
    "server_names",
    "server_tool_annotations",
    "side_effects_for",
    "spec_for",
    "tool_specs",
    "toolkit_exposed_names",
    "toolkit_specs",
    "validate_binding",
    "validate_catalog_bindings",
    "validate_factory_handler",
    "validate_surface_handler",
    "workflow_phases",
]

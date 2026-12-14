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
from pathlib import Path
import sys
from dataclasses import dataclass, replace
from typing import Any, Callable

from ._tool_catalog import (
    ANNOTATION_PROFILES,
    CATALOG,
    CATALOG_BY_NAME,
    KIND_COMPANION,
    KIND_SERVER,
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


def _import_handler_ref(handler_ref: str) -> Handler:
    module_name, _, attribute = handler_ref.partition(":")
    if not module_name or not attribute:
        raise ValueError(f"malformed handler_ref {handler_ref!r}")
    if module_name.startswith("omp_platform"):
        module = importlib.import_module(module_name)
    else:
        module = importlib.import_module(f".{module_name}", __package__)
    return getattr(module, attribute)


def resolve_handler(name: str) -> Handler:
    """Bind the handler named by the catalog row for ``name``."""
    entry = CATALOG_BY_NAME[name]
    if not entry.handler_ref:
        raise LookupError(f"tool {name!r} has no handler in this leaf ({entry.kind})")
    return _import_handler_ref(entry.handler_ref)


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
    )


@functools.lru_cache(maxsize=1)
def companion_specs() -> tuple[ToolSpecEntry, ...]:
    """Companion tool specs in registration order, with handlers bound."""
    return tuple(
        replace(_spec_from_catalog(entry), handler=resolve_handler(entry.name))
        for entry in catalog_entries(KIND_COMPANION)
    )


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
    "ToolSpecEntry",
    "annotations_for",
    "catalog_entries",
    "catalog_entry",
    "companion_names",
    "companion_side_effects",
    "companion_specs",
    "companion_tool_annotations",
    "mutating_solver_tools",
    "names",
    "projected_phases",
    "resolve_handler",
    "server_names",
    "server_tool_annotations",
    "side_effects_for",
    "spec_for",
    "tool_specs",
    "toolkit_exposed_names",
    "workflow_phases",
]

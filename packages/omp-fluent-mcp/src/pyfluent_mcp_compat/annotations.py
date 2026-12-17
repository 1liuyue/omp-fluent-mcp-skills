"""Truthful MCP behavior hints for companion tools and two official tools.

The official ``ansys.fluent.mcp.common.host.annotations`` map classifies the
shared leaf surface only. It has no entries for the companion tools, and three
of its labels are wrong for this process: ``compare_files`` is not read-only,
``screenshot`` changes the live graphics view when ``view`` is set, and
``simulation_report`` generates and exports files.

The official map is a module-level global of an installed package and is never
modified here. The public extension point is
:meth:`ansys.fluent.mcp.common.base.FluentLeafMCP.tool_annotations_for`, which
``CompatSolveMCP`` overrides. ``OFFICIAL_HINT_OVERRIDES`` wins first, then the
companion table, then the official classification.

``COMPANION_TOOL_ANNOTATIONS`` and ``SERVER_TOOL_ANNOTATIONS`` are derived from
:mod:`._tool_catalog` through :mod:`.tool_registry`; the profiles below are read
from that catalog too (copied, so mutating a public constant cannot rewrite the
single source of truth). A tool's declared behavior therefore cannot drift from
its registered metadata.

Classification rule (worst-case observable effect):

* ``readOnlyHint=True`` only for tools that launch no process, create no
  session, write no file, and leave the connected solver unchanged.
* ``destructiveHint=True`` for tools that create or overwrite files at a
  caller-supplied output path, or that allocate a new output file when that
  path is omitted. (Append-only non-overwriting host receipts written under an
  existing run's ``receipts/`` directory by ``compute_surface_integral`` /
  ``compute_boundary_flux`` do not overwrite caller outputs and stay
  ``SESSION_OR_PROCESS``.)
* ``idempotentHint=True`` only when repeating the same arguments allocates no
  process, session, or file. A repeated ``screenshot`` restores the same view.
  A repeated ``simulation_report`` export can create another file.
"""

from __future__ import annotations

from ._tool_catalog import ANNOTATION_PROFILES
from .tool_registry import (
    annotations_for as _annotations_for,
    companion_tool_annotations as _companion_tool_annotations,
    server_tool_annotations as _server_tool_annotations,
)

READ_ONLY: dict[str, bool] = dict(ANNOTATION_PROFILES["READ_ONLY"])

SESSION_OR_PROCESS: dict[str, bool] = dict(ANNOTATION_PROFILES["SESSION_OR_PROCESS"])

SESSION_CONTROL: dict[str, bool] = dict(ANNOTATION_PROFILES["SESSION_CONTROL"])

PROCESS_READ: dict[str, bool] = dict(ANNOTATION_PROFILES["PROCESS_READ"])

IRREVERSIBLE_SESSION: dict[str, bool] = dict(ANNOTATION_PROFILES["IRREVERSIBLE_SESSION"])

WRITES_OUTPUT: dict[str, bool] = dict(ANNOTATION_PROFILES["WRITES_OUTPUT"])

# ``screenshot(view=)`` calls ``restore_view`` / ``reset_to_default_view`` before
# capture. The same view is safe to repeat and no file is written, but the call
# is not read-only. ``simulation_report`` export writes HTML, PDF, or PPTX, and
# an omitted path allocates a new temporary file on every call.
OFFICIAL_HINT_OVERRIDES: dict[str, dict[str, bool]] = {
    "screenshot": {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
    },
    "simulation_report": WRITES_OUTPUT,
}

#: Behavior hints for every companion tool this project registers.
COMPANION_TOOL_ANNOTATIONS: dict[str, dict[str, bool]] = _companion_tool_annotations()

#: Behavior hints for the tools ``server.py`` registers itself.
SERVER_TOOL_ANNOTATIONS: dict[str, dict[str, bool]] = _server_tool_annotations()


def companion_annotations_for(tool_name: str | None) -> dict[str, bool] | None:
    """Return a copy of the companion hint profile, or ``None`` if unowned."""
    return _annotations_for(tool_name)


def official_hint_override_for(tool_name: str | None) -> dict[str, bool] | None:
    """Return a copy of an official-tool hint override, or ``None``."""
    if not tool_name:
        return None
    profile = OFFICIAL_HINT_OVERRIDES.get(tool_name)
    return dict(profile) if profile is not None else None


__all__ = [
    "COMPANION_TOOL_ANNOTATIONS",
    "IRREVERSIBLE_SESSION",
    "OFFICIAL_HINT_OVERRIDES",
    "PROCESS_READ",
    "READ_ONLY",
    "SERVER_TOOL_ANNOTATIONS",
    "SESSION_CONTROL",
    "SESSION_OR_PROCESS",
    "WRITES_OUTPUT",
    "companion_annotations_for",
    "official_hint_override_for",
]

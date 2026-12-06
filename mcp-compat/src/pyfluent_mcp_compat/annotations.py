"""Truthful MCP behavior hints for companion tools and two official tools.

The official ``ansys.fluent.mcp.common.host.annotations`` map classifies the
shared leaf surface only. It has no entries for the companion tools, and three
of its labels are wrong for this process: ``compare_files`` is not read-only,
``screenshot`` changes the live graphics view when ``view`` is set, and
``simulation_report`` generates and exports files.

The official map is a module-level global of an installed package and is never
modified here. The public extension point is
:meth:`ansys.fluent.mcp.common.base.FluentLeafMCP.tool_annotations_for`, which
``CompatSolveMCP`` overrides. ``OFFICIAL_HINT_OVERRIDES`` wins first, then this
companion table, then the official classification.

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

READ_ONLY: dict[str, bool] = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
}

SESSION_OR_PROCESS: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
}

SESSION_CONTROL: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
}

PROCESS_READ: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
}

IRREVERSIBLE_SESSION: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
}

WRITES_OUTPUT: dict[str, bool] = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
}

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

COMPANION_TOOL_ANNOTATIONS: dict[str, dict[str, bool]] = {
    "search_api": READ_ONLY,
    "settings_outline": READ_ONLY,
    "set_exposure_level": SESSION_CONTROL,
    "get_field_data": SESSION_OR_PROCESS,
    "compute_field_reduction": SESSION_OR_PROCESS,
    "get_monitors": SESSION_OR_PROCESS,
    "interrupt_solver": SESSION_CONTROL,
    "inspect_saved_case": PROCESS_READ,
    "case_snapshot": WRITES_OUTPUT,
    "journal_control": WRITES_OUTPUT,
    "resilient_control": SESSION_OR_PROCESS,
    "meshing_status": READ_ONLY,
    "switch_to_solver": IRREVERSIBLE_SESSION,
    "describe_parametric_study": READ_ONLY,
    "compatibility_report": READ_ONLY,
    "compute_flux_balance": READ_ONLY,
    "audit_mesh_h5": READ_ONLY,
    "convert_operating_point": READ_ONLY,
    "physics_oracle_check": READ_ONLY,
    "query_pitfalls": READ_ONLY,
    "preflight_resources": READ_ONLY,
    "autopilot_evaluate": READ_ONLY,
    "audit_monitor_out": READ_ONLY,
    "audit_yplus_distribution": READ_ONLY,
    "compute_gci_sensitivity": READ_ONLY,
    "audit_figure_vision": READ_ONLY,
    "compute_surface_integral": SESSION_OR_PROCESS,
    "compute_boundary_flux": SESSION_OR_PROCESS,
    "compare_files": SESSION_OR_PROCESS,
    "dpf_probe_results": WRITES_OUTPUT,
    "workbench_status": WRITES_OUTPUT,
    "render_xy_plot": WRITES_OUTPUT,
    "render_case_figure": WRITES_OUTPUT,
    "audit_step_geometry": WRITES_OUTPUT,
    "validate_vs_field": WRITES_OUTPUT,
    "cfd_preflight": WRITES_OUTPUT,
    "cfd_audit_run": WRITES_OUTPUT,
    "cfd_audit_figure": WRITES_OUTPUT,
}

SERVER_TOOL_ANNOTATIONS: dict[str, dict[str, bool]] = {
    "set_workflow_phase": SESSION_CONTROL,
    "apply_cfd_transaction": SESSION_OR_PROCESS,
}
"""Behavior hints for every companion tool this project registers."""

#: Side effects each companion tool discloses, for docs and tests.
COMPANION_TOOL_SIDE_EFFECTS: dict[str, tuple[str, ...]] = {
    "search_api": ("reads-api-tree",),
    "settings_outline": ("reads-live-settings",),
    "set_exposure_level": ("changes-session-exposure",),
    "get_field_data": ("reads-live-field-data", "optional-host-receipt"),
    "compute_field_reduction": ("reads-live-field-reduction", "optional-host-receipt"),
    "get_monitors": ("reads-live-monitor-data", "optional-host-receipt"),
    "interrupt_solver": ("interrupts-running-solve",),
    "inspect_saved_case": ("spawns-child-process", "reads-case-data"),
    "case_snapshot": ("writes-case-file", "replaces-session-case"),
    "journal_control": ("writes-journal-file", "toggles-journal"),
    "resilient_control": ("writes-checkpoints", "changes-session-state"),
    "meshing_status": ("reads-meshing-workflow",),
    "switch_to_solver": ("changes-session-mode",),
    "describe_parametric_study": ("reads-parametric-settings",),
    "compatibility_report": ("reads-installation-files",),
    "compute_flux_balance": ("none",),
    "audit_mesh_h5": ("reads-hdf5-mesh-file",),
    "convert_operating_point": ("none",),
    "physics_oracle_check": ("none",),
    "query_pitfalls": ("reads-pitfalls-catalog",),
    "preflight_resources": ("reads-host-memory-and-disk",),
    "autopilot_evaluate": ("reads-transcript-and-host-memory",),
    "audit_monitor_out": ("reads-monitor-file",),
    "audit_yplus_distribution": ("reads-yplus-csv-or-arrays",),
    "compute_gci_sensitivity": ("none",),
    "audit_figure_vision": ("reads-figure-png-and-receipt",),
    "compute_surface_integral": ("executes-report-command-in-live-session", "optional-host-receipt"),
    "compute_boundary_flux": ("executes-report-command-in-live-session", "optional-host-receipt"),
    "compare_files": ("launches-two-fluent-sessions", "two-license-checkouts"),
    "dpf_probe_results": ("spawns-child-process", "writes-out-dir-report"),
    "workbench_status": ("spawns-child-process", "starts-workbench-server", "writes-out-dir-report"),
    "render_xy_plot": (
        "spawns-child-process",
        "reads-source-data-files",
        "writes-out-png",
        "writes-out-pdf",
        "writes-out-svg",
    ),
    "render_case_figure": ("spawns-child-process", "reads-case-data", "writes-out-dir-figures"),
    "audit_step_geometry": ("reads-step-file", "optional-writes-clean-step"),
    "validate_vs_field": ("reads-csv-files", "optional-spawns-child-process", "optional-writes-plot-png"),
    "cfd_preflight": ("dispatches-offline-preflight-checks", "optional-writes-clean-step"),
    "cfd_audit_run": ("dispatches-offline-run-audits", "optional-writes-plot-or-pitfalls"),
    "cfd_audit_figure": ("dispatches-figure-audit-and-closed-loop-composition", "optional-writes-figures"),
}


def companion_annotations_for(tool_name: str | None) -> dict[str, bool] | None:
    """Return a copy of the companion hint profile, or ``None`` if unowned."""
    if not tool_name:
        return None
    profile = COMPANION_TOOL_ANNOTATIONS.get(tool_name) or SERVER_TOOL_ANNOTATIONS.get(tool_name)
    return dict(profile) if profile is not None else None


__all__ = [
    "COMPANION_TOOL_ANNOTATIONS",
    "COMPANION_TOOL_SIDE_EFFECTS",
    "IRREVERSIBLE_SESSION",
    "OFFICIAL_HINT_OVERRIDES",
    "PROCESS_READ",
    "READ_ONLY",
    "SESSION_CONTROL",
    "SESSION_OR_PROCESS",
    "WRITES_OUTPUT",
    "companion_annotations_for",
    "official_hint_override_for",
]


def official_hint_override_for(tool_name: str | None) -> dict[str, bool] | None:
    """Return a copy of an official-tool hint override, or ``None``."""
    if not tool_name:
        return None
    profile = OFFICIAL_HINT_OVERRIDES.get(tool_name)
    return dict(profile) if profile is not None else None

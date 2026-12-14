"""Pure-metadata catalog of every MCP tool this leaf registers (single source of truth).

This module is the one table every other view is derived from: the companion
``tools.py`` domain-tool list, the MCP behavior hints in ``annotations.py``, the
``WORKFLOW_PHASES`` / ``MUTATING_SOLVER_TOOLS`` phase policy in
``tool_workflow.py``, the zero-Fluent exposure list of ``toolkit_server.py``, and
the expected tool surface recorded in ``expected-tools.json`` /
``tool-dependency-graph.json``.

It is deliberately stdlib-only and handler-free: importing it must never pull in
``ansys.fluent.core``, ``ansys-fluent-mcp``, ``omp_platform`` or any tool module.
Handlers are named by ``handler_ref`` ("module:attribute") and bound on demand by
``tool_registry.py``.

Entry kinds:

* ``companion`` — tools this leaf registers on top of the official SolveMCP
  surface (``tools.py``); description and behavior hints are owned here.
* ``server`` — tools ``server.py`` registers itself (``set_workflow_phase``,
  ``apply_cfd_transaction``); the handler is a closure, so ``handler_ref`` is
  empty and the description stays next to the registration.
* ``upstream`` — tools inherited from the installed ``ansys-fluent-mcp`` leaf.
  Only their phase membership and read-only-phase mutating classification are
  recorded here; descriptions and behavior hints are owned by that package
  (plus ``annotations.OFFICIAL_HINT_OVERRIDES`` for the two mislabelled ones).
* ``toolkit`` — entry points that exist only on the zero-Fluent
  ``omp-cfd-toolkit-mcp`` server (``toolkit_server.py``).

``side_effects`` is empty for ``upstream`` entries because this leaf does not own
those disclosures; every owned entry states its observable effects.
"""
from __future__ import annotations

from dataclasses import dataclass

KIND_COMPANION = "companion"
KIND_SERVER = "server"
KIND_UPSTREAM = "upstream"
KIND_TOOLKIT = "toolkit"
#: Local reimplementations of upstream tools. They are not plain upstream rows:
#: description, connection requirement, side effects and handler live here.
KIND_OVERRIDE = "override"

#: How a catalog row yields its canonical callable. ``handler`` binds the
#: callable named by ``handler_ref`` directly; ``factory`` calls it with the
#: registering server to obtain a server-bound callable.
BINDING_HANDLER = "handler"
BINDING_FACTORY = "factory"

#: Read-only phases exposed by ``set_workflow_phase`` (``all`` enables everything).
PHASES: tuple[str, ...] = ("frame", "mesh", "solve", "post", "audit")
PHASE_ALL = PHASES

#: Tool -> Workflow Step mapping. ``tool_registry`` projects each step's
#: ``tool_phases`` from ``references/steps.md``; this table owns only the mapping,
#: never the phase vocabulary. Unmapped upstream tools keep their catalog phases.
ALL_STEPS = ("frame_run", "audit_inputs", "preflight_physics_resources", "baseline_session", "validate_setup", "execute_solve", "audit_convergence_conservation", "validate_results", "render_and_audit_figures", "decide_delivery")
TOOL_STEPS: dict[str, tuple[str, ...]] = {
    "compatibility_report": ALL_STEPS,
    "search_api": ("frame_run", "audit_inputs", "execute_solve"),
    "settings_outline": ("execute_solve",),
    "set_exposure_level": ("execute_solve",),
    "get_field_data": ("validate_results",),
    "compute_field_reduction": ("validate_results",),
    "get_monitors": ("audit_convergence_conservation",),
    "interrupt_solver": ("execute_solve",),
    "inspect_saved_case": ("frame_run", "validate_results", "decide_delivery"),
    "case_snapshot": ("execute_solve",),
    "journal_control": ("execute_solve",),
    "resilient_control": ("execute_solve",),
    "meshing_status": ("audit_inputs",),
    "switch_to_solver": ("baseline_session",),
    "describe_parametric_study": ("validate_results",),
    "compare_files": ("validate_results",),
    "compute_surface_integral": ("audit_convergence_conservation",),
    "compute_flux_balance": ("audit_convergence_conservation",),
    "compute_boundary_flux": ("audit_convergence_conservation",),
    "dpf_probe_results": ("validate_results",),
    "workbench_status": ("frame_run",),
    "render_xy_plot": ("render_and_audit_figures",),
    "render_case_figure": ("render_and_audit_figures",),
    "audit_mesh_h5": ("audit_inputs", "decide_delivery"),
    "convert_operating_point": ("preflight_physics_resources",),
    "audit_step_geometry": ("audit_inputs",),
    "physics_oracle_check": ("preflight_physics_resources",),
    "query_pitfalls": ("preflight_physics_resources", "audit_inputs", "decide_delivery"),
    "preflight_resources": ("preflight_physics_resources", "audit_inputs"),
    "evaluate_recovery": ("execute_solve", "validate_results"),
    "autopilot_evaluate": ("audit_convergence_conservation",),
    "audit_monitor_out": ("audit_convergence_conservation",),
    "validate_vs_field": ("validate_results",),
    "audit_yplus_distribution": ("validate_results",),
    "compute_gci_sensitivity": ("validate_results",),
    "audit_figure_vision": ("render_and_audit_figures",),
    "create_run": ("frame_run",),
    "request_permission_grant": ("frame_run",),
    "approve_gate": ("decide_delivery",),
    "revoke_grant": ALL_STEPS,
    "promote_round": ("render_and_audit_figures",),
    "cfd_preflight": ("preflight_physics_resources", "audit_inputs", "decide_delivery"),
    "cfd_audit_run": ("execute_solve", "validate_results"),
    "cfd_audit_figure": ("render_and_audit_figures",),
    "set_workflow_phase": ALL_STEPS,
    "apply_cfd_transaction": ("validate_setup", "execute_solve"),
    "connect": ("baseline_session", "execute_solve", "validate_results"),
    "disconnect": ALL_STEPS,
    "run_code": ("validate_setup", "execute_solve"),
    "validate_code": ("validate_setup", "execute_solve"),
    "session_status": ALL_STEPS,
    "summarize_setup": ("execute_solve", "validate_results"),
    "solver_status": ("execute_solve", "validate_results"),
    "probe_path": ("audit_inputs", "execute_solve"),
    "describe_path": ("audit_inputs", "execute_solve"),
    "get_state": ("execute_solve",),
    "list_fields": ("execute_solve", "validate_results"),
    "list_named_objects": ("execute_solve",),
    "find_named_object": ("execute_solve",),
    "find_api": ("frame_run", "audit_inputs", "execute_solve"),
    "screenshot": ("render_and_audit_figures",),
    "simulation_report": ("audit_convergence_conservation",),
    "mesh_quality": ("validate_setup",),
    "describe_named_object_template": ("baseline_session",),
    "get_active_status": ("baseline_session",),
    "get_allowed_values": ("baseline_session",),
    "get_help": ("baseline_session",),
    "get_targeted_context": ("baseline_session",),
    "select_named_objects": ("baseline_session",),
    "inspect_case_fast": ("baseline_session",),
    "distill_pitfall": ("decide_delivery",),
    "compose_publication_figure": ("render_and_audit_figures",),
    "list_artifacts": ("decide_delivery",),
    "show_artifact": ("decide_delivery",),
    "export_artifact": ("decide_delivery",),
}

PROFILE_READ_ONLY = "READ_ONLY"
PROFILE_SESSION_OR_PROCESS = "SESSION_OR_PROCESS"
PROFILE_SESSION_CONTROL = "SESSION_CONTROL"
PROFILE_PROCESS_READ = "PROCESS_READ"
PROFILE_IRREVERSIBLE_SESSION = "IRREVERSIBLE_SESSION"
PROFILE_WRITES_OUTPUT = "WRITES_OUTPUT"

#: MCP hint profiles (worst-case observable effect), keyed by profile name.
ANNOTATION_PROFILES: dict[str, dict[str, bool]] = {
    PROFILE_READ_ONLY: {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
    },
    PROFILE_SESSION_OR_PROCESS: {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
    },
    PROFILE_SESSION_CONTROL: {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
    },
    PROFILE_PROCESS_READ: {
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
    },
    PROFILE_IRREVERSIBLE_SESSION: {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
    },
    PROFILE_WRITES_OUTPUT: {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
    },
}


@dataclass(frozen=True)
class ToolCatalogEntry:
    """Immutable metadata row; ``handler_ref`` is resolved by ``tool_registry``."""

    name: str
    description: str
    handler_ref: str
    requires_live_session: bool
    annotation_profile: str | None
    side_effects: tuple[str, ...]
    phases: tuple[str, ...]
    mutating: bool
    toolkit_exposed: bool
    kind: str
    binding_kind: str = BINDING_HANDLER
    override_of: str | None = None


CATALOG: tuple[ToolCatalogEntry, ...] = (
    ToolCatalogEntry(
        name="compatibility_report",
        description=(
            "Report Fluent/PyFluent/MCP/schema compatibility without launching Fluent. Side effects: read-only "
            "inspection of installation files, schema tree, and package metadata."
        ),
        handler_ref="tool_compat:compatibility_report_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-installation-files",),
        phases=PHASE_ALL,
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="search_api",
        description=(
            "Search the Fluent API tree via ansys.fluent.core.search using semantic, wildcard or whole-word "
            "matching. Returns ranked paths for probe_path/describe_path. Read-only, offline; semantic mode "
            "requires the optional nltk extra."
        ),
        handler_ref="tool_search:search_api_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-api-tree",),
        phases=("frame", "mesh", "solve"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="settings_outline",
        description=(
            "Return active children/commands, exposure level, allowed values, defaults, units and optional "
            "state/print_state for one or more settings paths. Read-only live settings metadata; does not "
            "mutate the case."
        ),
        handler_ref="tool_settings:settings_outline_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-live-settings",),
        phases=("solve",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="set_exposure_level",
        description=(
            "Set the session-scoped settings exposure level (stable, beta, alpha) so beta/alpha objects become "
            "visible. Side effects: changes session API visibility only; no case change."
        ),
        handler_ref="tool_settings:set_exposure_level_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_SESSION_CONTROL,
        side_effects=("changes-session-exposure",),
        phases=("solve",),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="get_field_data",
        description=(
            "Read one scalar/vector field on named surfaces as bounded samples plus finite min/max/mean and "
            "non-finite counts. Never returns full arrays or zeros for missing data. Side effects: solver field "
            "request; optional receipt_run_dir writes a receipt."
        ),
        handler_ref="tool_fields:get_field_data_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_SESSION_OR_PROCESS,
        side_effects=(
            "reads-live-field-data",
            "optional-host-receipt",
        ),
        phases=("post",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="compute_field_reduction",
        description=(
            "Compute one declared field reduction (area, area_average, area_integral, sum, sum_if, minimum, "
            "maximum, mass_average, mass_flow_average, volume, count, count_if) with explicit locations and "
            "units. Side effects: solver reduction; optional receipt_run_dir writes a receipt."
        ),
        handler_ref="tool_fields:compute_field_reduction_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_SESSION_OR_PROCESS,
        side_effects=(
            "reads-live-field-reduction",
            "optional-host-receipt",
        ),
        phases=("post",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="get_monitors",
        description=(
            "Return bounded tails and finite statistics for live monitor sets; safe during a solve. Missing "
            "monitor data is monitors_unavailable, never zero. Side effects: reads solver.monitors; optional "
            "receipt_run_dir writes a receipt."
        ),
        handler_ref="tool_monitors:get_monitors_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_SESSION_OR_PROCESS,
        side_effects=(
            "reads-live-monitor-data",
            "optional-host-receipt",
        ),
        phases=("solve", "post"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="interrupt_solver",
        description=(
            "Interrupt the running solve command and return the iteration before/after. Bypasses the operation "
            "guard so it can run while iterate() is in flight; a later iterate() continues from the in-memory "
            "solution."
        ),
        handler_ref="tool_monitors:interrupt_solver_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_SESSION_CONTROL,
        side_effects=("interrupts-running-solve",),
        phases=("solve",),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="inspect_saved_case",
        description=(
            "Inspect a saved .cas.h5/.dat.h5 pair offline with FileSession: surfaces, scalar/vector fields, "
            "global ranges and bounded samples. Never launches Fluent or checks out a license. Side effects: "
            "spawns a child interpreter and reads the input files; verifies inputs unchanged."
        ),
        handler_ref="adapter_file:inspect_saved_case_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_PROCESS_READ,
        side_effects=(
            "spawns-child-process",
            "reads-case-data",
        ),
        phases=("frame", "post", "audit"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="case_snapshot",
        description=(
            "Capture the complete setup of the current solver to a case file, or apply a saved CaseSnapshot to "
            "the current solver. Applying replaces the case and, unless include_mesh=false, the mesh. Side "
            "effects: writes a case file or replaces the session case."
        ),
        handler_ref="tool_session:case_snapshot_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "writes-case-file",
            "replaces-session-case",
        ),
        phases=("solve",),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="journal_control",
        description=(
            "Start, stop or inspect the session Python journal. Side effects: creates/overwrites a journal file "
            "when start is requested; stop returns its size and SHA-256."
        ),
        handler_ref="tool_session:journal_control_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "writes-journal-file",
            "toggles-journal",
        ),
        phases=("solve",),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="resilient_control",
        description=(
            "Inspect or control resilient mode: status, checkpoint, rollback, undo, redo, wait_for_standbys, "
            "events or disable. Connect with connect_kwargs={'resilient_mode': true} to enable it. Side "
            "effects: checkpoints/rollback/undo/redo change session state and may write files."
        ),
        handler_ref="tool_session:resilient_control_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "writes-checkpoints",
            "changes-session-state",
        ),
        phases=("solve",),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="meshing_status",
        description=(
            "Return the open meshing workflow type, task names and bounded task state. Read-only; returns "
            "meshing=false for solver sessions."
        ),
        handler_ref="tool_meshing:meshing_status_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-meshing-workflow",),
        phases=("mesh",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="switch_to_solver",
        description=(
            "Switch a Meshing/PureMeshing session to solver mode and adopt the returned solver. Irreversible "
            "for the meshing object; verify session_status afterwards."
        ),
        handler_ref="tool_meshing:switch_to_solver_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_IRREVERSIBLE_SESSION,
        side_effects=("changes-session-mode",),
        phases=("mesh",),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="describe_parametric_study",
        description=(
            "Describe settings.parametric_studies: studies, design points, current design point and optional "
            "input parameters. Read-only; mutations stay on run_code + validate_code."
        ),
        handler_ref="tool_parametric:describe_parametric_study_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-parametric-settings",),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="compare_files",
        description=(
            "Compare two Fluent case/mesh files sequentially in version-pinned headless 1-core sessions with "
            "mandatory per-session cleanup proofs (unproven cleanup fails closed). Side effects: launches two "
            "owned Fluent sessions (two license checkouts); not read-only."
        ),
        handler_ref="tool_compare:compare_files_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_SESSION_OR_PROCESS,
        side_effects=(
            "launches-two-fluent-sessions",
            "two-license-checkouts",
        ),
        phases=(),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
        override_of="compare_files",
    ),
    ToolCatalogEntry(
        name="compute_surface_integral",
        description=(
            "Compute a Fluent surface integral or vertex average with units via a validated report command. "
            "Requires explicit domain when multiple domains exist. Side effects: solver report activity (no "
            "case change); optional receipt_run_dir writes to receipts/."
        ),
        handler_ref="tool_surface:surface_integral_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_SESSION_OR_PROCESS,
        side_effects=(
            "executes-report-command-in-live-session",
            "optional-host-receipt",
        ),
        phases=("post",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="compute_flux_balance",
        description=(
            "Pure arithmetic sum of caller-supplied signed boundary fluxes and optional relative imbalance "
            "(requires explicit denominator; reports net_difference = reported_net - recomputed_net). Side "
            "effects: none (no session, no writes)."
        ),
        handler_ref="tool_surface:flux_balance_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("none",),
        phases=("post", "audit"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="compute_boundary_flux",
        description=(
            "Compute solver-native mass-flow Flux Report via results.report.fluxes.mass_flow "
            "(precision='double', omits inactive domain/physics/boundaries). prefer_file=False reads "
            "flux_stdout (no file_name); prefer_file=True uses temp file_name (flux_file) and deletes it. Every "
            "requested zone must appear. Side effects: solver report activity (no case change); optional "
            "receipt_run_dir writes to receipts/."
        ),
        handler_ref="tool_flux:boundary_flux_tool",
        requires_live_session=True,
        annotation_profile=PROFILE_SESSION_OR_PROCESS,
        side_effects=(
            "executes-report-command-in-live-session",
            "optional-host-receipt",
        ),
        phases=("post",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="dpf_probe_results",
        description=(
            "Probe paired CFF .cas.h5/.dat.h5 offline via PyDPF InProcessServer in a dedicated interpreter "
            "(quantity='field-stats' or 'surface-flux'). Never launches Fluent. Side effects: spawns child "
            "interpreter; optional out_dir writes dpf_probe_results.json."
        ),
        handler_ref="peripheral_adapters:dpf_probe_results_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "spawns-child-process",
            "writes-out-dir-report",
        ),
        phases=("post", "audit"),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="workbench_status",
        description=(
            "Launch an owned headless Ansys Workbench 24.2 server in a dedicated interpreter, run one read-only "
            "version/state query, and verify process/port cleanup. Side effects: spawns child interpreter & "
            "headless Workbench; optional out_dir writes workbench_status.json."
        ),
        handler_ref="peripheral_adapters:workbench_status_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "spawns-child-process",
            "starts-workbench-server",
            "writes-out-dir-report",
        ),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="render_xy_plot",
        description=(
            "Render single-line (legacy x/y) or multi-series (line/scatter/bar/histogram/spectrum) XY plots via "
            "matplotlib Agg with unit compatibility checks and PNG/PDF/SVG verification receipts. Side effects: "
            "spawns child interpreter, reads source data files, creates/overwrites output files."
        ),
        handler_ref="peripheral_adapters:render_xy_plot_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "spawns-child-process",
            "reads-source-data-files",
            "writes-out-png",
            "writes-out-pdf",
            "writes-out-svg",
        ),
        phases=("post",),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="render_case_figure",
        description=(
            "Render contour/vector/mesh/stack figures from saved .cas.h5/.dat.h5 (or rerender existing "
            "manifest) off-screen via PyVista without Fluent or license; supports smooth nodal contours, "
            "shared/explicit ranges, and export QC receipts (receipt proves export only; open image to "
            "inspect). Checks source case/data size and mtime before and after rendering. Side effects: spawns "
            "child process and writes arrays, figures, and receipts."
        ),
        handler_ref="peripheral_adapters:render_case_figure_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "spawns-child-process",
            "reads-case-data",
            "writes-out-dir-figures",
        ),
        phases=("post",),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="audit_mesh_h5",
        description=(
            "Read-only HDF5 audit of .msh.h5/.cas.h5 via h5py without Fluent or license: boundary/cell zones, "
            "garbled CAD names, recursive ctype counts, node bbox, and optional BOI density ratios. Side "
            "effects: reads specified HDF5 file only; no process launched, nothing written."
        ),
        handler_ref="tool_mesh:audit_mesh_h5_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-hdf5-mesh-file",),
        phases=("frame", "mesh", "audit"),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="convert_operating_point",
        description=(
            "L0 normal<->actual gas operating-point conversion (Nm3/h, m3/h, kg/s, m/s), density, viscosity, "
            "Re/Ma, and multi-input conflict detection. Read-only, offline."
        ),
        handler_ref="sop_tools:convert_operating_point_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("none",),
        phases=("frame",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="audit_step_geometry",
        description=(
            "L1 STEP pre-flight audit (ISO header/footer, non-ASCII lines, units, solid/shell watertightness) "
            "with optional non-destructive ASCII clean output and B-Rep manifest. Offline. Side effects: reads "
            "step_path; writes clean_output_path if supplied."
        ),
        handler_ref="sop_tools:audit_step_geometry_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "reads-step-file",
            "optional-writes-clean-step",
        ),
        phases=("frame",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="physics_oracle_check",
        description=(
            "L2/L3 order-of-magnitude physics oracle (Re regime, Haaland/Darcy pressure drop, mass continuity, "
            "y+ wall-treatment parity). Read-only, offline; verdict caps at EVIDENCE-COMPLETE."
        ),
        handler_ref="sop_tools:physics_oracle_check_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("none",),
        phases=("frame",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="query_pitfalls",
        description=(
            "L2 PyFluent/CFD pitfalls knowledge base lookup by symptom/code text or full catalog. Read-only, "
            "offline."
        ),
        handler_ref="sop_tools:query_pitfalls_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-pitfalls-catalog",),
        phases=("frame", "mesh", "audit"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="preflight_resources",
        description=(
            "L2 host resource probe: measures real RAM, Windows CommitLimit/CommitAvailable, CPU count, and "
            "free disk space, estimating Fluent OOM headroom for a target cell_count. Read-only, offline."
        ),
        handler_ref="sop_tools:preflight_resources_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-host-memory-and-disk",),
        phases=("frame", "mesh"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="evaluate_recovery",
        description=(
            "Evaluate one bounded convergence-recovery step from transcript evidence: healthy, "
            "rollback-and-tune, revise-scheme, human escalation or halted. Dry-run by default; "
            "writes derived/recovery_plan.json and never applies a solver mutation directly. "
            "Offline; non-dry telemetry requires an active write grant."
        ),
        handler_ref="tool_recovery:evaluate_recovery_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=("reads-transcript", "optional-writes-recovery-plan-and-events"),
        phases=("solve", "post", "audit"),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="autopilot_evaluate",
        description=(
            "L3 solver guard: parses Fluent GBK/UTF-8 transcript residuals, checks live host Commit memory, "
            "detects pre-divergence/oscillation/stall/monitor-drift, and emits bounded PyFluent next steps. "
            "Read-only, offline."
        ),
        handler_ref="sop_tools:autopilot_evaluate_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-transcript-and-host-memory",),
        phases=("solve", "audit"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="audit_monitor_out",
        description=(
            "L3 Fluent .out monitor stability auditor: computes tail-window relative drift (< 1%), peak-to-peak "
            "fluctuation, and trend slope for every physical monitor. Read-only, offline."
        ),
        handler_ref="sop_tools:audit_monitor_out_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-monitor-file",),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="validate_vs_field",
        description=(
            "L4a measured-vs-CFD reality validation: aligns field/DCS CSV and CFD CSV (by ID or 1D coordinate), "
            "computes MAE/RMSE/Bias/MAPE/R^2, and optionally renders a 2-panel comparison PNG. Offline. Reads "
            "CSV inputs and writes plot_path if supplied. Side effects: writes derived/l4a_*.json (and updates "
            "run.json input_provenance sensitivity_evidence) when run_dir is supplied."
        ),
        handler_ref="sop_tools:validate_vs_field_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "reads-csv-files",
            "optional-spawns-child-process",
            "optional-writes-plot-png",
            "optional-writes-derived-json",
        ),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="audit_yplus_distribution",
        description=(
            "L4a area-weighted wall y+ band auditor: computes exact area % in [0,1], (1,30), [30,300], >300 "
            "plus weighted p50/mean/p95/p99 and wall-treatment compatibility verdict. Offline. Side effects: "
            "writes derived/l4a_*.json (and updates run.json input_provenance sensitivity_evidence) when "
            "run_dir is supplied."
        ),
        handler_ref="sop_tools:audit_yplus_distribution_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "reads-yplus-csv-or-arrays",
            "optional-writes-derived-json",
        ),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="compute_gci_sensitivity",
        description=(
            "L4a ASME/Celik (2008) 3-grid GCI calculator (apparent order p, phi_ext, GCI_fine_21, asymptotic "
            "ratio) and OAT parameter sensitivity ranker for Class-C assumptions. Offline. Side effects: writes "
            "derived/l4a_*.json (and updates run.json input_provenance sensitivity_evidence) when run_dir is "
            "supplied."
        ),
        handler_ref="sop_tools:compute_gci_sensitivity_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "computes-offline-gci-or-sensitivity",
            "optional-writes-derived-json",
        ),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="audit_figure_vision",
        description=(
            "L4b adversarial vision critic for rendered PNG figures, recipes, and receipts: detects blank "
            "frames, low resolution, banned colormaps, colorbar clipping, and flat facets. Read-only, offline."
        ),
        handler_ref="sop_tools:audit_figure_vision_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-figure-png-and-receipt",),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="list_artifacts",
        description=(
            "List manifest-backed artifact metadata for one run with optional step, result-version "
            "and kind filters. Read-only; never returns artifact contents."
        ),
        handler_ref="tool_artifacts:list_artifacts_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-run-manifest",),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="show_artifact",
        description=(
            "Show a bounded text preview or metadata for one artifact inside a run. Read-only; "
            "binary artifacts return metadata only and path escape is rejected."
        ),
        handler_ref="tool_artifacts:show_artifact_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-one-run-artifact",),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="export_artifact",
        description=(
            "Export one in-run artifact to a destination outside the run, with sha256/size proof. "
            "Refuses overwrite unless explicitly requested; writes the destination file."
        ),
        handler_ref="tool_artifacts:export_artifact_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=("writes-export-destination",),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="create_run",
        description=(
            "Create a human-named Fluent run directory (<case>-<task>-<MMDD-HHmm>) with the frozen "
            "workflow contract, inputs, README and evidence layout, then return the three-option "
            "permission prompt. Offline; writes run artifacts only."
        ),
        handler_ref="tool_control:create_run_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=("creates-run-directory", "copies-input-files", "writes-run-contract"),
        phases=("frame",),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="request_permission_grant",
        description=(
            "Request the human Permission Grant prompt, or record a grant only after an explicit "
            "named-human confirmation. Scopes: read-only, write-approved, full-delegation. Offline; "
            "writes run.json authorization only on confirmed grants."
        ),
        handler_ref="tool_control:request_permission_grant_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=("optional-writes-authorization-grant",),
        phases=("frame",),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="approve_gate",
        description=(
            "Request or record a version-bound Physical PASS, FAIL-ACCEPTED or Delegated PASS for "
            "one declared gate. Human approvals require explicit confirmation; delegated approval "
            "requires an active full-delegation grant. Offline; writes gates.json."
        ),
        handler_ref="tool_control:approve_gate_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=("writes-gate-signoff",),
        phases=("audit",),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="revoke_grant",
        description=(
            "Revoke the active Permission Grant immediately. Later authorized actions are blocked "
            "until a new run or grant is created. Offline; writes run.json authorization."
        ),
        handler_ref="tool_control:revoke_grant_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=("revokes-authorization-grant",),
        phases=PHASE_ALL,
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="promote_round",
        description=(
            "Promote a result version to the human case/ and results/ view only after every "
            "declared gate is mechanically closed and all existing signoffs remain valid. "
            "Offline; copies case/data and writes current.json/manifest.json."
        ),
        handler_ref="tool_control:promote_round_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=("copies-case-data", "updates-current-result-version", "writes-manifest"),
        phases=("post", "audit"),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="cfd_preflight",
        description=(
            "High-cohesion L0-L2 offline preflight dispatcher: convert_operating_point, audit_step_geometry, "
            "physics_oracle_check, query_pitfalls, preflight_resources, and run_bundle. run_bundle writes "
            "derived/preflight_bundle.json and fails closed on blockers. Offline."
        ),
        handler_ref="tool_workflow:cfd_preflight_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "dispatches-offline-preflight-checks",
            "optional-writes-clean-step",
        ),
        phases=("frame", "mesh", "audit"),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="cfd_audit_run",
        description=(
            "High-cohesion L3-L4a offline run audit & pitfall flywheel dispatcher: autopilot_evaluate, "
            "audit_monitor_out, validate_vs_field, audit_yplus_distribution, compute_gci_sensitivity, "
            "distill_pitfall. Offline. Side effects: dispatches offline audits; optional writes to the "
            "supplied plot path or pitfalls catalog."
        ),
        handler_ref="tool_workflow:cfd_audit_run_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "dispatches-offline-run-audits",
            "optional-writes-plot-or-pitfalls",
        ),
        phases=("solve", "post", "audit"),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="cfd_audit_figure",
        description=(
            "High-cohesion L4b figure audit & closed-loop publication figure composition dispatcher: "
            "audit_figure_vision, compose_publication_figure. Offline. Side effects: dispatches the audit "
            "and the closed-loop composition; optional writes of figures under out_dir."
        ),
        handler_ref="tool_workflow:cfd_audit_figure_tool",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "dispatches-figure-audit-and-closed-loop-composition",
            "optional-writes-figures",
        ),
        phases=("post", "audit"),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_COMPANION,
    ),
    ToolCatalogEntry(
        name="set_workflow_phase",
        description=(
            "Dynamically scope visible MCP tools to a CFD workflow phase "
            "('all', 'frame', 'mesh', 'solve', 'post', 'audit'). In read-only "
            "phases ('frame', 'post', 'audit'), mutating solver tools are "
            "physically hidden from tools/list."
        ),
        handler_ref="server:set_workflow_phase_binding",
        requires_live_session=False,
        annotation_profile=PROFILE_SESSION_CONTROL,
        side_effects=("changes-visible-tool-surface",),
        phases=PHASE_ALL,
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_SERVER,
        binding_kind=BINDING_FACTORY,
    ),
    ToolCatalogEntry(
        name="apply_cfd_transaction",
        description=(
            "Atomically validate, checkpoint/snapshot, apply a Python solver patch, "
            "optionally run bounded verification iterations (<=200) with autopilot/NaN "
            "telemetry checks, and automatically roll back on failure or divergence. "
            "Streams MCP progress notifications when supported by the client."
        ),
        handler_ref="server:apply_cfd_transaction_binding",
        requires_live_session=True,
        annotation_profile=PROFILE_SESSION_OR_PROCESS,
        side_effects=(
            "runs-session-code",
            "writes-checkpoint",
            "optional-runs-verification-iterations",
        ),
        phases=("mesh", "solve"),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_SERVER,
        binding_kind=BINDING_FACTORY,
    ),
    ToolCatalogEntry(
        name="connect",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("mesh", "solve", "post"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="disconnect",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("mesh", "solve", "post"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="run_code",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("mesh", "solve"),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="validate_code",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("mesh", "solve"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="session_status",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=PHASE_ALL,
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="summarize_setup",
        description=(
            "Return the full solver setup summary — models, materials, boundary "
            "conditions, solver settings, discretization schemes, and limits — in a "
            "single call. Equivalent to Fluent's Report > Summary. Read-only."
        ),
        handler_ref="server:summarize_setup_binding",
        requires_live_session=True,
        annotation_profile=None,
        side_effects=("reads-live-settings", "writes-temporary-report-file"),
        phases=("solve", "post"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_OVERRIDE,
        binding_kind=BINDING_FACTORY,
        override_of="summarize_setup",
    ),
    ToolCatalogEntry(
        name="solver_status",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("solve", "post"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="probe_path",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("mesh", "solve"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="describe_path",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("mesh", "solve"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
        override_of="describe_path",
    ),
    ToolCatalogEntry(
        name="get_state",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("solve",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="list_fields",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("solve", "post"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
        override_of="list_fields",
    ),
    ToolCatalogEntry(
        name="list_named_objects",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=("solve",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="find_named_object",
        description=(
            "Resolve a symbolic name across every named-object collection. "
            "Returns matches or a structured error payload."
        ),
        handler_ref="server:find_named_object_binding",
        requires_live_session=True,
        annotation_profile=None,
        side_effects=("reads-live-settings",),
        phases=("solve",),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_OVERRIDE,
        binding_kind=BINDING_FACTORY,
        override_of="find_named_object",
    ),
    ToolCatalogEntry(
        name="find_api",
        description=(
            "Retrieve candidate Fluent settings APIs from the configured catalog. "
            "Returns ranked hits or a structured error payload."
        ),
        handler_ref="server:find_api_binding",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=("reads-api-catalog",),
        phases=("frame", "mesh", "solve"),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_OVERRIDE,
        binding_kind=BINDING_FACTORY,
        override_of="find_api",
    ),
    ToolCatalogEntry(
        name="screenshot",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=(),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="simulation_report",
        description=(
            "Generate or export a rich simulation report from the connected solver session. Actions:\n"
            "  • generate — create a named simulation report.\n"
            "  • export_html — export an existing report as HTML. An existing output_path is refused.\n"
            "  • export_pdf — export as PDF. An existing output_path is refused.\n"
            "  • export_pptx — export as PowerPoint. An existing output_path is refused.\n"
            "  • list — list previously generated reports.\n"
            "Returns the output path or report list."
        ),
        handler_ref="server:simulation_report_binding",
        requires_live_session=True,
        annotation_profile=None,
        side_effects=("writes-report-output",),
        phases=(),
        mutating=True,
        toolkit_exposed=False,
        kind=KIND_OVERRIDE,
        binding_kind=BINDING_FACTORY,
        override_of="simulation_report",
    ),
    ToolCatalogEntry(
        name="mesh_quality",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="describe_named_object_template",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="get_active_status",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="get_allowed_values",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="get_help",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="get_targeted_context",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="select_named_objects",
        description="",
        handler_ref="",
        requires_live_session=False,
        annotation_profile=None,
        side_effects=(),
        phases=(),
        mutating=False,
        toolkit_exposed=False,
        kind=KIND_UPSTREAM,
    ),
    ToolCatalogEntry(
        name="inspect_case_fast",
        description=(
            "Zero-license millisecond CaseFile + DataFile metadata & variable reader: "
            "surfaces, RP variables and field ranges without launching Fluent."
        ),
        handler_ref="omp_platform.case_reader_fast:inspect_case_fast",
        requires_live_session=False,
        annotation_profile=PROFILE_READ_ONLY,
        side_effects=("reads-case-metadata",),
        phases=(),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_TOOLKIT,
    ),
    ToolCatalogEntry(
        name="distill_pitfall",
        description=(
            "Distill a resolved CFD run lesson into omp_platform/data/pitfalls.json "
            "(dry_run=True by default)."
        ),
        handler_ref="omp_platform.distill_pitfall:distill_pitfall",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=("optional-writes-pitfalls-catalog",),
        phases=(),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_TOOLKIT,
    ),
    ToolCatalogEntry(
        name="compose_publication_figure",
        description=(
            "Closed-loop publication figure composer + 4-Pass/Vision audit + autofix."
        ),
        handler_ref="omp_platform.figure_pipeline:compose_publication_figure",
        requires_live_session=False,
        annotation_profile=PROFILE_WRITES_OUTPUT,
        side_effects=(
            "writes-figures",
            "optional-runs-journal-audit",
            "optional-runs-figure-qc-and-acceptance",
        ),
        phases=(),
        mutating=False,
        toolkit_exposed=True,
        kind=KIND_TOOLKIT,
    ),
)

CATALOG_BY_NAME: dict[str, ToolCatalogEntry] = {entry.name: entry for entry in CATALOG}

if len(CATALOG_BY_NAME) != len(CATALOG):  # pragma: no cover - guards a duplicated row
    raise RuntimeError("duplicate tool name in _tool_catalog.CATALOG")

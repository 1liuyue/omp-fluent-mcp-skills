"""Companion tool registry — imports focused tool modules.

This file only declares which tools exist and how they are wired into the MCP
surface. Tool implementations live in dedicated modules:
  - tool_compat: environment/profile compatibility report
  - tool_compare: sequential case/mesh comparison with cleanup proof
  - tool_surface: surface integrals and flux balance
  - tool_flux: boundary flux reports
  - tool_mesh: offline HDF5 mesh/BOI auditor
  - peripheral_adapters: DPF, Workbench, XY and viz adapters
  - sop_tools: offline L0-L4b CFD SOP & diagnostic tools backed by omp_platform
"""
from __future__ import annotations

import functools
from typing import Any, Callable

from ansys.fluent.mcp.common.domain_tools import DomainTool, DomainToolSpec

from .tool_compat import compatibility_report_tool
from .tool_compare import compare_files_tool, compare_files_sequential
from .tool_surface import surface_integral_tool, flux_balance_tool
from .tool_flux import boundary_flux_tool
from .tool_mesh import audit_mesh_h5_tool
from .tool_search import search_api_tool
from .tool_settings import set_exposure_level_tool, settings_outline_tool
from .tool_fields import compute_field_reduction_tool, get_field_data_tool
from .tool_monitors import get_monitors_tool, interrupt_solver_tool
from .adapter_file import inspect_saved_case_tool
from .tool_session import case_snapshot_tool, journal_control_tool, resilient_control_tool
from .tool_meshing import meshing_status_tool, switch_to_solver_tool
from .tool_parametric import describe_parametric_study_tool
from ._helpers import generated_root as _generated_root, profile_manifest_root as _profile_manifest_root, resolve_ansys_root as _resolve_ansys_root, root_key as _root_key
from .discovery import discover_environment
from ansys.fluent.mcp.solve.lib.compare_tools import collect_compare_snapshot
from .peripheral_adapters import (
    dpf_probe_results_tool,
    render_case_figure_tool,
    render_xy_plot_tool,
    workbench_status_tool,
)
from .sop_tools import (
    audit_figure_vision_tool,
    audit_monitor_out_tool,
    audit_step_geometry_tool,
    audit_yplus_distribution_tool,
    autopilot_evaluate_tool,
    compute_gci_sensitivity_tool,
    convert_operating_point_tool,
    physics_oracle_check_tool,
    preflight_resources_tool,
    query_pitfalls_tool,
    validate_vs_field_tool,
)
from .tool_workflow import (
    cfd_audit_figure_tool,
    cfd_audit_run_tool,
    cfd_preflight_tool,
)


_ERROR_CLASS = {
    "path_probe_failed": "probe",
    "unknown_operation_path": "probe",
    "validation_failed": "probe",
    "field_getter_unavailable": "probe",
    "field_getter_failed": "probe",
    "unknown_field": "probe",
    "unknown_monitor_set": "probe",
    "invalid_fluent_path": "precondition",
    "field_data_unavailable": "unavailable",
    "field_reduction_failed": "output",
    "insufficient_memory": "unavailable",
    "monitors_unavailable": "unavailable",
    "interrupt_unavailable": "precondition",
    "interrupt_failed": "output",
    "semantic_search_unavailable": "configuration",
    "search_failed": "probe",
    "exposure_level_unsupported": "configuration",
    "snapshot_output_exists": "precondition",
    "snapshot_incompatible": "precondition",
    "snapshot_zone_mismatch": "precondition",
    "snapshot_failed": "output",
    "journal_exists": "precondition",
    "journal_already_active": "precondition",
    "journal_not_active": "precondition",
    "resilient_not_enabled": "precondition",
    "resilient_enable_failed": "configuration",
    "resilient_control_failed": "output",
    "not_meshing_session": "precondition",
    "switch_to_solver_failed": "output",
    "parametric_study_unavailable": "precondition",
    "file_session_failed": "output",
    "inactive_path": "precondition",
    "unknown_surface": "precondition",
    "domain_required": "precondition",
    "unknown_domain": "precondition",
    "invalid_arguments": "precondition",
    "incompatible_units": "precondition",
    "invalid_denominator": "precondition",
    "invalid_flux_value": "precondition",
    "invalid-compare-input": "precondition",
    "input_missing": "precondition",
    "input_mismatch": "precondition",
    "rerender_requires_extract": "precondition",
    "result_incomplete": "output",
    "result_not_finite": "output",
    "report_failed": "output",
    "compare-read-failed": "output",
    "compare-snapshot-failed": "output",
    "result_parse_failed": "output",
    "script_failed": "output",
    "output_missing": "output",
    "validation_unavailable": "configuration",
    "ambiguous-ansys-root": "configuration",
    "ansys-root-profile-mismatch": "configuration",
    "ansys-root-not-found": "configuration",
    "generated-root-not-found": "configuration",
    "profile_configuration_error": "configuration",
    "profile_missing": "configuration",
    "profile_unreadable": "configuration",
    "profile_stale": "configuration",
    "environment_not_configured": "configuration",
    "interpreter_missing": "configuration",
    "compare-cleanup-unconfirmed": "integrity",
    "cleanup_failed": "integrity",
    "input_modified": "integrity",
    "receipt_write_failed": "integrity",
    "compare-launch-failed": "unavailable",
    "transaction_rolled_back": "output",
    "transaction_failed": "output",
    "composer_failed": "output",
    "script_missing": "configuration",
}

#: Single registered backend route after the three-server collapse. Every tool
#: resolved by this leaf runs through this compat server; the route field lets a
#: run record name the executor instead of inferring it from a tool name.
COMPAT_ROUTE = "pyfluent-compat"


def _with_route_and_error_class(handler: Callable[..., Any], tool: str) -> Callable[..., Any]:
    """Attach tool, route and error_class so a saved result is a self-describing receipt."""

    @functools.wraps(handler)
    async def wrapped(*args: Any, **kwargs: Any) -> Any:
        result = await handler(*args, **kwargs)
        if not isinstance(result, dict):
            return result
        enriched = dict(result)
        enriched.setdefault("tool", tool)
        enriched.setdefault("route", COMPAT_ROUTE)
        if enriched.get("status") == "error" and "error_class" not in enriched:
            code = enriched.get("error_code")
            enriched["error_class"] = _ERROR_CLASS.get(str(code), "unknown")
        return enriched

    return wrapped


def companion_domain_tools() -> list[DomainTool]:
    return [
        DomainTool(
            spec=DomainToolSpec(
                name="compatibility_report",
                description=(
                    "Report Fluent/PyFluent/MCP/schema compatibility without launching Fluent. "
                    "Side effects: read-only inspection of installation files, schema tree, and package metadata."
                ),
            ),
            handler=_with_route_and_error_class(compatibility_report_tool, "compatibility_report"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="search_api",
                description=(
                    "Search the Fluent API tree via ansys.fluent.core.search using semantic, wildcard "
                    "or whole-word matching. Returns ranked paths for probe_path/describe_path. "
                    "Read-only, offline; semantic mode requires the optional nltk extra."
                ),
            ),
            handler=_with_route_and_error_class(search_api_tool, "search_api"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="settings_outline",
                description=(
                    "Return active children/commands, exposure level, allowed values, defaults, "
                    "units and optional state/print_state for one or more settings paths. "
                    "Read-only live settings metadata; does not mutate the case."
                ),
            ),
            handler=_with_route_and_error_class(settings_outline_tool, "settings_outline"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="set_exposure_level",
                description=(
                    "Set the session-scoped settings exposure level (stable, beta, alpha) so beta/alpha "
                    "objects become visible. Side effects: changes session API visibility only; no case change."
                ),
            ),
            handler=_with_route_and_error_class(set_exposure_level_tool, "set_exposure_level"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="get_field_data",
                description=(
                    "Read one scalar/vector field on named surfaces as bounded samples plus finite "
                    "min/max/mean and non-finite counts. Never returns full arrays or zeros for missing data. "
                    "Side effects: solver field request; optional receipt_run_dir writes a receipt."
                ),
            ),
            handler=_with_route_and_error_class(get_field_data_tool, "get_field_data"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="compute_field_reduction",
                description=(
                    "Compute one declared field reduction (area, area_average, area_integral, sum, sum_if, "
                    "minimum, maximum, mass_average, mass_flow_average, volume, count, count_if) with explicit "
                    "locations and units. Side effects: solver reduction; optional receipt_run_dir writes a receipt."
                ),
            ),
            handler=_with_route_and_error_class(compute_field_reduction_tool, "compute_field_reduction"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="get_monitors",
                description=(
                    "Return bounded tails and finite statistics for live monitor sets; safe during a solve. "
                    "Missing monitor data is monitors_unavailable, never zero. "
                    "Side effects: reads solver.monitors; optional receipt_run_dir writes a receipt."
                ),
            ),
            handler=_with_route_and_error_class(get_monitors_tool, "get_monitors"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="interrupt_solver",
                description=(
                    "Interrupt the running solve command and return the iteration before/after. "
                    "Bypasses the operation guard so it can run while iterate() is in flight; "
                    "a later iterate() continues from the in-memory solution."
                ),
            ),
            handler=_with_route_and_error_class(interrupt_solver_tool, "interrupt_solver"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="inspect_saved_case",
                description=(
                    "Inspect a saved .cas.h5/.dat.h5 pair offline with FileSession: surfaces, scalar/vector "
                    "fields, global ranges and bounded samples. Never launches Fluent or checks out a license. "
                    "Side effects: spawns a child interpreter and reads the input files; verifies inputs unchanged."
                ),
            ),
            handler=_with_route_and_error_class(inspect_saved_case_tool, "inspect_saved_case"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="case_snapshot",
                description=(
                    "Capture the complete setup of the current solver to a case file, or apply a saved "
                    "CaseSnapshot to the current solver. Applying replaces the case and, unless include_mesh=false, "
                    "the mesh. Side effects: writes a case file or replaces the session case."
                ),
            ),
            handler=_with_route_and_error_class(case_snapshot_tool, "case_snapshot"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="journal_control",
                description=(
                    "Start, stop or inspect the session Python journal. Side effects: creates/overwrites "
                    "a journal file when start is requested; stop returns its size and SHA-256."
                ),
            ),
            handler=_with_route_and_error_class(journal_control_tool, "journal_control"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="resilient_control",
                description=(
                    "Inspect or control resilient mode: status, checkpoint, rollback, undo, redo, "
                    "wait_for_standbys, events or disable. Connect with connect_kwargs={'resilient_mode': true} "
                    "to enable it. Side effects: checkpoints/rollback/undo/redo change session state and may write files."
                ),
            ),
            handler=_with_route_and_error_class(resilient_control_tool, "resilient_control"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="meshing_status",
                description=(
                    "Return the open meshing workflow type, task names and bounded task state. "
                    "Read-only; returns meshing=false for solver sessions."
                ),
            ),
            handler=_with_route_and_error_class(meshing_status_tool, "meshing_status"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="switch_to_solver",
                description=(
                    "Switch a Meshing/PureMeshing session to solver mode and adopt the returned solver. "
                    "Irreversible for the meshing object; verify session_status afterwards."
                ),
            ),
            handler=_with_route_and_error_class(switch_to_solver_tool, "switch_to_solver"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="describe_parametric_study",
                description=(
                    "Describe settings.parametric_studies: studies, design points, current design point "
                    "and optional input parameters. Read-only; mutations stay on run_code + validate_code."
                ),
            ),
            handler=_with_route_and_error_class(describe_parametric_study_tool, "describe_parametric_study"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="compare_files",
                description=(
                    "Compare two Fluent case/mesh files sequentially in version-pinned headless 1-core sessions "
                    "with mandatory per-session cleanup proofs (unproven cleanup fails closed). "
                    "Side effects: launches two owned Fluent sessions (two license checkouts); not read-only."
                ),
            ),
            handler=_with_route_and_error_class(compare_files_tool, "compare_files"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="compute_surface_integral",
                description=(
                    "Compute a Fluent surface integral or vertex average with units via a validated report command. "
                    "Requires explicit domain when multiple domains exist. "
                    "Side effects: solver report activity (no case change); optional receipt_run_dir writes to receipts/."
                ),
            ),
            handler=_with_route_and_error_class(surface_integral_tool, "compute_surface_integral"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="compute_flux_balance",
                description=(
                    "Pure arithmetic sum of caller-supplied signed boundary fluxes and optional relative imbalance "
                    "(requires explicit denominator; reports net_difference = reported_net - recomputed_net). "
                    "Side effects: none (no session, no writes)."
                ),
            ),
            handler=_with_route_and_error_class(flux_balance_tool, "compute_flux_balance"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="compute_boundary_flux",
                description=(
                    "Compute solver-native mass-flow Flux Report via results.report.fluxes.mass_flow (precision='double', "
                    "omits inactive domain/physics/boundaries). prefer_file=False reads flux_stdout (no file_name); "
                    "prefer_file=True uses temp file_name (flux_file) and deletes it. Every requested zone must appear. "
                    "Side effects: solver report activity (no case change); optional receipt_run_dir writes to receipts/."
                ),
            ),
            handler=_with_route_and_error_class(boundary_flux_tool, "compute_boundary_flux"),
            requires_live_session=True,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="dpf_probe_results",
                description=(
                    "Probe paired CFF .cas.h5/.dat.h5 offline via PyDPF InProcessServer in a dedicated interpreter "
                    "(quantity='field-stats' or 'surface-flux'). Never launches Fluent. "
                    "Side effects: spawns child interpreter; optional out_dir writes dpf_probe_results.json."
                ),
            ),
            handler=_with_route_and_error_class(dpf_probe_results_tool, "dpf_probe_results"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="workbench_status",
                description=(
                    "Launch an owned headless Ansys Workbench 24.2 server in a dedicated interpreter, run one "
                    "read-only version/state query, and verify process/port cleanup. "
                    "Side effects: spawns child interpreter & headless Workbench; optional out_dir writes workbench_status.json."
                ),
            ),
            handler=_with_route_and_error_class(workbench_status_tool, "workbench_status"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="render_xy_plot",
                description=(
                    "Render single-line (legacy x/y) or multi-series (line/scatter/bar/histogram/spectrum) XY plots "
                    "via matplotlib Agg with unit compatibility checks and PNG/PDF/SVG verification receipts. "
                    "Side effects: spawns child interpreter, reads source data files, creates/overwrites output files."
                ),
            ),
            handler=_with_route_and_error_class(render_xy_plot_tool, "render_xy_plot"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="render_case_figure",
                description=(
                    "Render contour/vector/mesh/stack figures from saved .cas.h5/.dat.h5 (or rerender existing manifest) "
                    "off-screen via PyVista without Fluent or license; supports smooth nodal contours, shared/explicit ranges, "
                    "and export QC receipts (receipt proves export only; open image to inspect). "
                    "Side effects: spawns child process and writes arrays, figures, and receipts."
                ),
            ),
            handler=_with_route_and_error_class(render_case_figure_tool, "render_case_figure"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="audit_mesh_h5",
                description=(
                    "Read-only HDF5 audit of .msh.h5/.cas.h5 via h5py without Fluent or license: boundary/cell zones, "
                    "garbled CAD names, recursive ctype counts, node bbox, and optional BOI density ratios. "
                    "Side effects: reads specified HDF5 file only; no process launched, nothing written."
                ),
            ),
            handler=_with_route_and_error_class(audit_mesh_h5_tool, "audit_mesh_h5"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="convert_operating_point",
                description=(
                    "L0 normal<->actual gas operating-point conversion (Nm3/h, m3/h, kg/s, m/s), density, viscosity, "
                    "Re/Ma, and multi-input conflict detection. Read-only, offline."
                ),
            ),
            handler=_with_route_and_error_class(convert_operating_point_tool, "convert_operating_point"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="audit_step_geometry",
                description=(
                    "L1 STEP pre-flight audit (ISO header/footer, non-ASCII lines, units, solid/shell watertightness) "
                    "with optional non-destructive ASCII clean output and B-Rep manifest. Offline. "
                    "Side effects: reads step_path; writes clean_output_path if supplied."
                ),
            ),
            handler=_with_route_and_error_class(audit_step_geometry_tool, "audit_step_geometry"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="physics_oracle_check",
                description=(
                    "L2/L3 order-of-magnitude physics oracle (Re regime, Haaland/Darcy pressure drop, mass continuity, "
                    "y+ wall-treatment parity). Read-only, offline; verdict caps at EVIDENCE-COMPLETE."
                ),
            ),
            handler=_with_route_and_error_class(physics_oracle_check_tool, "physics_oracle_check"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="query_pitfalls",
                description=(
                    "L2 PyFluent/CFD pitfalls knowledge base lookup by symptom/code text or full catalog. "
                    "Read-only, offline."
                ),
            ),
            handler=_with_route_and_error_class(query_pitfalls_tool, "query_pitfalls"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="preflight_resources",
                description=(
                    "L2 host resource probe: measures real RAM, Windows CommitLimit/CommitAvailable, CPU count, "
                    "and free disk space, estimating Fluent OOM headroom for a target cell_count. Read-only, offline."
                ),
            ),
            handler=_with_route_and_error_class(preflight_resources_tool, "preflight_resources"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="autopilot_evaluate",
                description=(
                    "L3 solver guard: parses Fluent GBK/UTF-8 transcript residuals, checks live host Commit memory, "
                    "detects pre-divergence/oscillation/stall/monitor-drift, and emits bounded PyFluent next steps. "
                    "Read-only, offline."
                ),
            ),
            handler=_with_route_and_error_class(autopilot_evaluate_tool, "autopilot_evaluate"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="audit_monitor_out",
                description=(
                    "L3 Fluent .out monitor stability auditor: computes tail-window relative drift (< 1%), "
                    "peak-to-peak fluctuation, and trend slope for every physical monitor. Read-only, offline."
                ),
            ),
            handler=_with_route_and_error_class(audit_monitor_out_tool, "audit_monitor_out"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="validate_vs_field",
                description=(
                    "L4a measured-vs-CFD reality validation: aligns field/DCS CSV and CFD CSV (by ID or 1D coordinate), "
                    "computes MAE/RMSE/Bias/MAPE/R^2, and optionally renders a 2-panel comparison PNG. Offline. "
                    "Side effects: reads CSV inputs; writes plot_path if supplied."
                ),
            ),
            handler=_with_route_and_error_class(validate_vs_field_tool, "validate_vs_field"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="audit_yplus_distribution",
                description=(
                    "L4a area-weighted wall y+ band auditor: computes exact area % in [0,1], (1,30), [30,300], >300 "
                    "plus weighted p50/mean/p95/p99 and wall-treatment compatibility verdict. Read-only, offline."
                ),
            ),
            handler=_with_route_and_error_class(audit_yplus_distribution_tool, "audit_yplus_distribution"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="compute_gci_sensitivity",
                description=(
                    "L4a ASME/Celik (2008) 3-grid GCI calculator (apparent order p, phi_ext, GCI_fine_21, asymptotic ratio) "
                    "and OAT parameter sensitivity ranker for Class-C assumptions. Read-only, offline."
                ),
            ),
            handler=_with_route_and_error_class(compute_gci_sensitivity_tool, "compute_gci_sensitivity"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="audit_figure_vision",
                description=(
                    "L4b adversarial vision critic for rendered PNG figures, recipes, and receipts: detects blank frames, "
                    "low resolution, banned colormaps, colorbar clipping, and flat facets. Read-only, offline."
                ),
            ),
            handler=_with_route_and_error_class(audit_figure_vision_tool, "audit_figure_vision"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="cfd_preflight",
                description=(
                    "High-cohesion L0-L1 offline preflight dispatcher: convert_operating_point, audit_step_geometry, "
                    "physics_oracle_check, query_pitfalls, preflight_resources. Offline."
                ),
            ),
            handler=_with_route_and_error_class(cfd_preflight_tool, "cfd_preflight"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="cfd_audit_run",
                description=(
                    "High-cohesion L3-L4a offline run audit & pitfall flywheel dispatcher: autopilot_evaluate, "
                    "audit_monitor_out, validate_vs_field, audit_yplus_distribution, compute_gci_sensitivity, "
                    "distill_pitfall. Offline."
                ),
            ),
            handler=_with_route_and_error_class(cfd_audit_run_tool, "cfd_audit_run"),
            requires_live_session=False,
        ),
        DomainTool(
            spec=DomainToolSpec(
                name="cfd_audit_figure",
                description=(
                    "High-cohesion L4b figure audit & closed-loop publication figure composition dispatcher: "
                    "audit_figure_vision, compose_publication_figure. Offline."
                ),
            ),
            handler=_with_route_and_error_class(cfd_audit_figure_tool, "cfd_audit_figure"),
            requires_live_session=False,
        ),
    ]

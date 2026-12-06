"""Phase-scoped dynamic toolset definitions and high-cohesion compound SOP tools.

Provides:
  1. ``WORKFLOW_PHASES``: explicit allowlists for ``set_workflow_phase`` so
     agents can shrink the active MCP tool surface to the current CFD stage and
     physically hide mutating solver tools during read-only ``frame`` / ``post``
     / ``audit`` stages.
  2. Three high-cohesion compound tools (``cfd_preflight``, ``cfd_audit_run``,
     ``cfd_audit_figure``) that dispatch cleanly to ``omp_platform`` kernels.
"""
from __future__ import annotations

from typing import Any

from .sop_tools import (
    audit_figure_vision_tool,
    audit_monitor_out_tool,
    audit_step_geometry_tool,
    audit_yplus_distribution_tool,
    autopilot_evaluate_tool,
    compute_gci_sensitivity_tool,
    convert_operating_point_tool,
    ensure_workspace_on_path,
    physics_oracle_check_tool,
    preflight_resources_tool,
    query_pitfalls_tool,
    validate_vs_field_tool,
)

ensure_workspace_on_path()
from omp_platform.case_reader_fast import inspect_case_fast  # noqa: E402
from omp_platform.distill_pitfall import distill_pitfall  # noqa: E402
from omp_platform.figure_pipeline import compose_publication_figure  # noqa: E402

MUTATING_SOLVER_TOOLS: frozenset[str] = frozenset(
    {
        "run_code",
        "apply_cfd_transaction",
        "switch_to_solver",
        "case_snapshot",
        "journal_control",
        "resilient_control",
        "interrupt_solver",
        "set_exposure_level",
        "screenshot",
        "simulation_report",
        "compare_files",
    }
)

_CORE_CONTROL = {
    "set_workflow_phase",
    "session_status",
    "compatibility_report",
}

WORKFLOW_PHASES: dict[str, set[str] | None] = {
    "all": None,  # Enable all registered tools
    "frame": _CORE_CONTROL
    | {
        "cfd_preflight",
        "convert_operating_point",
        "audit_step_geometry",
        "physics_oracle_check",
        "query_pitfalls",
        "preflight_resources",
        "inspect_saved_case",
        "audit_mesh_h5",
        "search_api",
        "find_api",
    },
    "mesh": _CORE_CONTROL
    | {
        "connect",
        "disconnect",
        "validate_code",
        "run_code",
        "apply_cfd_transaction",
        "meshing_status",
        "switch_to_solver",
        "audit_mesh_h5",
        "cfd_preflight",
        "query_pitfalls",
        "preflight_resources",
        "probe_path",
        "describe_path",
        "search_api",
        "find_api",
    },
    "solve": _CORE_CONTROL
    | {
        "connect",
        "disconnect",
        "solver_status",
        "summarize_setup",
        "validate_code",
        "run_code",
        "apply_cfd_transaction",
        "case_snapshot",
        "journal_control",
        "resilient_control",
        "get_monitors",
        "interrupt_solver",
        "settings_outline",
        "set_exposure_level",
        "probe_path",
        "describe_path",
        "get_state",
        "list_fields",
        "list_named_objects",
        "find_named_object",
        "search_api",
        "find_api",
        "cfd_audit_run",
        "autopilot_evaluate",
    },
    "post": _CORE_CONTROL
    | {
        "connect",
        "disconnect",
        "solver_status",
        "summarize_setup",
        "inspect_saved_case",
        "dpf_probe_results",
        "get_field_data",
        "compute_field_reduction",
        "compute_boundary_flux",
        "compute_surface_integral",
        "compute_flux_balance",
        "get_monitors",
        "list_fields",
        "render_case_figure",
        "render_xy_plot",
        "cfd_audit_run",
        "cfd_audit_figure",
    },
    "audit": _CORE_CONTROL
    | {
        "inspect_saved_case",
        "audit_mesh_h5",
        "dpf_probe_results",
        "compute_flux_balance",
        "cfd_preflight",
        "cfd_audit_run",
        "cfd_audit_figure",
        "autopilot_evaluate",
        "audit_monitor_out",
        "validate_vs_field",
        "audit_yplus_distribution",
        "compute_gci_sensitivity",
        "audit_figure_vision",
        "query_pitfalls",
    },
}


async def cfd_preflight_tool(
    backend: Any,
    *,
    action: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Unified L0-L1 offline preflight dispatcher (operating point, STEP, oracle, pitfalls, resources)."""
    key = str(action or "").strip().lower()
    kwargs = dict(params or {})
    if key == "inspect_case_fast":
        return inspect_case_fast(**kwargs)
    dispatch = {
        "convert_operating_point": convert_operating_point_tool,
        "audit_step_geometry": audit_step_geometry_tool,
        "physics_oracle_check": physics_oracle_check_tool,
        "query_pitfalls": query_pitfalls_tool,
        "preflight_resources": preflight_resources_tool,
    }
    fn = dispatch.get(key)
    if fn is None:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"unknown cfd_preflight action {action!r}",
            "allowed_actions": sorted([*dispatch, "inspect_case_fast"]),
        }
    return await fn(**kwargs)


async def cfd_audit_run_tool(
    backend: Any,
    *,
    action: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Unified L3-L4a offline run audit & pitfall distillation dispatcher."""
    key = str(action or "").strip().lower()
    kwargs = dict(params or {})
    if key == "distill_pitfall":
        return distill_pitfall(**kwargs)
    dispatch = {
        "autopilot_evaluate": autopilot_evaluate_tool,
        "audit_monitor_out": audit_monitor_out_tool,
        "validate_vs_field": validate_vs_field_tool,
        "audit_yplus_distribution": audit_yplus_distribution_tool,
        "compute_gci_sensitivity": compute_gci_sensitivity_tool,
    }
    fn = dispatch.get(key)
    if fn is None:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"unknown cfd_audit_run action {action!r}",
            "allowed_actions": sorted([*dispatch, "distill_pitfall"]),
        }
    return await fn(**kwargs)


async def cfd_audit_figure_tool(
    backend: Any,
    *,
    action: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Unified L4b figure audit & closed-loop publication figure composition dispatcher."""
    key = str(action or "").strip().lower()
    kwargs = dict(params or {})
    if key == "audit_figure_vision":
        return await audit_figure_vision_tool(**kwargs)
    if key == "compose_publication_figure":
        return compose_publication_figure(**kwargs)
    return {
        "status": "error",
        "error_code": "invalid_arguments",
        "message": f"unknown cfd_audit_figure action {action!r}",
        "allowed_actions": ["audit_figure_vision", "compose_publication_figure"],
    }

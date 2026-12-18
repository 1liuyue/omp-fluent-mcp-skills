"""Tool visibility projections shared by CLI checks and server dispatch."""
CORE_TOOL_PROFILE: frozenset[str] = frozenset({
    "apply_cfd_transaction",
    "audit_mesh_h5",
    "audit_step_geometry",
    "cfd_audit_figure",
    "cfd_audit_run",
    "cfd_preflight",
    "compute_boundary_flux",
    "compute_field_reduction",
    "compute_flux_balance",
    "connect",
    "describe_path",
    "disconnect",
    "get_field_data",
    "get_monitors",
    "get_state",
    "inspect_saved_case",
    "interrupt_solver",
    "mesh_quality",
    "meshing_status",
    "render_case_figure",
    "search_api",
    "session_status",
    "settings_outline",
    "solver_status",
    "summarize_setup",
    "switch_to_solver",
    "validate_code",
})

#: Administrative governance tools hidden from MCP under ``policy="standard"`` (still available via CLI or ``policy="strict"``).
STRICT_ADMIN_TOOLS: frozenset[str] = frozenset({
    "approve_gate",
    "create_run",
    "export_artifact",
    "list_artifacts",
    "promote_round",
    "request_permission_grant",
    "revoke_grant",
    "set_workflow_phase",
    "show_artifact",
})


_SESSION = frozenset({"session_status", "connect", "disconnect", "solver_status",
                      "compatibility_report", "settings_outline", "describe_path", "search_api"})
_FILES = frozenset({"cfd_preflight", "cfd_audit_run", "cfd_audit_figure", "inspect_saved_case",
                    "audit_mesh_h5", "audit_step_geometry", "render_case_figure",
                    "render_xy_plot", "compare_files", "dpf_probe_results"})
PROFILES = {
    "minimal": _SESSION,
    "core": CORE_TOOL_PROFILE,
    "offline": _FILES,
    "meshing": _SESSION | {"meshing_status", "switch_to_solver", "cfd_preflight", "mesh_quality",
                           "audit_mesh_h5", "audit_step_geometry", "validate_code", "apply_cfd_transaction"},
    "solver": CORE_TOOL_PROFILE - {"render_case_figure", "cfd_audit_figure", "switch_to_solver"},
    "post": _SESSION | _FILES | {"compute_field_reduction", "get_field_data", "list_fields",
                                 "compute_flux_balance", "compute_surface_integral"},
    "research": _FILES | {"compute_gci_sensitivity", "validate_vs_field", "audit_monitor_out",
                          "audit_yplus_distribution", "physics_oracle_check", "audit_figure_vision"},
    "full": None,
}
VALID_TOOL_PROFILES = frozenset(PROFILES)


def visible_names(inventory, policy, profile):
    if policy not in ("standard", "strict"):
        raise ValueError("unknown policy")
    allowed = PROFILES[profile]
    names = frozenset(inventory)
    if allowed is not None:
        names &= allowed
    return names - STRICT_ADMIN_TOOLS if policy == "standard" else names

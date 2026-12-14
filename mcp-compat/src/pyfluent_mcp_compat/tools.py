"""Companion tool registration — the leaf's adapter over the tool catalog.

Every tool name, description, behavior hint, side effect, workflow phase and
toolkit exposure is declared once in :mod:`._tool_catalog` and projected by
:mod:`.tool_registry`; this module only binds those specs to the official
``DomainTool`` registration surface and stamps each result with its tool name,
route and error class. Tool implementations live in dedicated modules:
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
from dataclasses import dataclass
from typing import Any, Callable

from ansys.fluent.mcp.common.domain_tools import DomainTool, DomainToolSpec
from ansys.fluent.mcp.solve.lib.compare_tools import collect_compare_snapshot

#: Re-exported handler surface (kept for callers and tests that import it here).
from .tool_compat import compatibility_report_tool
from .tool_compare import compare_files_sequential
from .tool_flux import boundary_flux_tool
from .tool_surface import flux_balance_tool, surface_integral_tool
from ._helpers import (
    generated_root as _generated_root,
    profile_manifest_root as _profile_manifest_root,
    resolve_ansys_root as _resolve_ansys_root,
    root_key as _root_key,
)
from .discovery import discover_environment
from .tool_registry import BindingKind, InvocationMode, companion_specs


@dataclass(frozen=True)
class CompatDomainTool(DomainTool):
    """A companion domain tool that carries its binding mode to registration.

    Upstream ``DomainTool`` always injects the leaf backend into the handler's
    leading positional parameter. The mode field lets this leaf's registration
    hook keep that behavior for ``BACKEND_INJECTED`` tools while registering
    ``STANDALONE`` tools (e.g. the run-context tools) with their ordinary wire
    parameters untouched.
    """

    invocation_mode: InvocationMode = InvocationMode.BACKEND_INJECTED
    binding_kind: BindingKind = BindingKind.HANDLER
    override_of: str | None = None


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
    "source_flowfield_mutated": "integrity",
    "receipt_write_failed": "integrity",
    "compare-launch-failed": "unavailable",
    "transaction_rolled_back": "output",
    "transaction_failed": "output",
    "composer_failed": "output",
    "script_missing": "configuration",
    "invalid_run_name": "precondition",
    "run_exists": "precondition",
    "run_create_failed": "output",
    "permission_unconfirmed": "precondition",
    "permission_denied": "precondition",
    "approval_unconfirmed": "precondition",
    "acceptance_unconfirmed": "precondition",
    "invalid_delegation": "precondition",
    "gate_not_ready": "precondition",
    "unknown_gate": "precondition",
    "gates_unavailable": "unavailable",
    "signoff_invalid": "integrity",
    "invalid_version": "precondition",
    "invalid_current_version": "integrity",
    "version_not_ready": "precondition",
    "promote_failed": "output",
    "revoke_failed": "output",
    "recovery_failed": "output",
    "artifact_list_failed": "output",
    "artifact_show_failed": "precondition",
    "artifact_export_failed": "precondition",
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
    """Register every companion tool declared in the catalog, in catalog order."""
    return [
        CompatDomainTool(
            spec=DomainToolSpec(name=spec.name, description=spec.description),
            handler=_with_route_and_error_class(spec.handler, spec.name),
            requires_live_session=spec.requires_live_session,
            invocation_mode=spec.invocation_mode,
            binding_kind=spec.binding_kind,
            override_of=spec.override_of,
        )
        for spec in companion_specs()
    ]

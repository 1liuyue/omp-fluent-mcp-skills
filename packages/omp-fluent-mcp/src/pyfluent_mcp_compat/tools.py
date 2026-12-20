"""Companion tool registration — the leaf's adapter over the tool catalog.

Every tool name, description, behavior hint, side effect, workflow phase and
toolkit exposure is declared once in :mod:`._tool_catalog` and projected by
:mod:`.tool_registry`; this module only binds those specs to the official
``DomainTool`` registration surface and stamps each dict result with its tool
name and transport route via the shared identity wrapper. Error classification
stays with the producer. Tool implementations live in dedicated modules:
  - tool_compat: environment/profile compatibility report
  - tool_compare: sequential case/mesh comparison with cleanup proof
  - tool_surface: surface integrals and flux balance
  - tool_flux: boundary flux reports
  - tool_mesh: offline HDF5 mesh/BOI auditor
  - adapter_{dpf,workbench,plot,viz}: DPF, Workbench, XY and viz adapters
  - sop_tools: offline L0-L4b CFD SOP & diagnostic tools backed by omp_platform
"""
from __future__ import annotations

from dataclasses import dataclass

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
from .error_receipt_typed import receipt_guard
from .tool_registry import (
    COMPAT_ROUTE,
    BindingKind,
    InvocationMode,
    bind_wire_callable,
    companion_specs,
)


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


def companion_domain_tools() -> list[DomainTool]:
    """Register every companion tool declared in the catalog, in catalog order."""
    return [
        CompatDomainTool(
            spec=DomainToolSpec(name=spec.name, description=spec.description),
            handler=bind_wire_callable(
                spec.handler,
                tool=spec.name,
                route=COMPAT_ROUTE,
                error_guard=lambda fn, _name=spec.name: receipt_guard(
                    fn, tool=_name, route=COMPAT_ROUTE
                ),
            ),
            requires_live_session=spec.requires_live_session,
            invocation_mode=spec.invocation_mode,
            binding_kind=spec.binding_kind,
            override_of=spec.override_of,
        )
        for spec in companion_specs()
    ]

"""Phase-scoped dynamic toolset definitions and high-cohesion compound SOP tools.

Provides:
  1. ``WORKFLOW_PHASES`` / ``MUTATING_SOLVER_TOOLS``: allowlists for
     ``set_workflow_phase`` so agents can shrink the active MCP tool surface to
     the current CFD stage and physically hide mutating solver tools during
     read-only ``frame`` / ``post`` / ``audit`` stages. Both are derived from
     :mod:`._tool_catalog` (via :mod:`.tool_registry`), never hand-maintained.
  2. Three high-cohesion compound tools (``cfd_preflight``, ``cfd_audit_run``,
     ``cfd_audit_figure``) that dispatch cleanly to ``omp_platform`` kernels.
"""
from __future__ import annotations

import asyncio
from typing import Any

from omp_platform.workflow.actions import AUDIT, PREFLIGHT, describe_actions

from .error_receipt import error_envelope, recovery_directive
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
from .tool_registry import mutating_solver_tools, workflow_phases

ensure_workspace_on_path()
from omp_platform.case_reader_fast import inspect_case_fast  # noqa: E402
from omp_platform.distill_pitfall import distill_pitfall  # noqa: E402
from omp_platform.figure_pipeline import compose_publication_figure  # noqa: E402
from omp_platform.preflight_bundle import run_preflight_bundle  # noqa: E402

#: Tools that mutate the live session and are physically hidden from the
#: read-only ``frame`` / ``post`` / ``audit`` phases.
MUTATING_SOLVER_TOOLS: frozenset[str] = mutating_solver_tools()

#: Phase allowlists; ``all`` (``None``) enables every registered tool.
WORKFLOW_PHASES: dict[str, set[str] | None] = workflow_phases()


def _invalid_action(tool: str, action: str, allowed: list[str]) -> dict[str, Any]:
    """Producer-declared companion error envelope for an unknown action."""
    return error_envelope(
        error_code="invalid_arguments",
        message=f"unknown {tool} action {action!r}",
        error_class="precondition",
        recovery=recovery_directive(
            "fix_arguments", hint="call one of the allowed actions"
        ),
        allowed_actions=allowed,
    )


async def _workflow_call(fn, kwargs):
    try:
        return await asyncio.to_thread(fn, **kwargs)
    except (ValueError, TypeError, KeyError, AttributeError, ArithmeticError) as exc:
        return error_envelope(
            error_code="invalid_arguments", error_class="precondition",
            message=f"{fn.__name__}: {exc}",
            recovery=recovery_directive("fix_arguments", hint="use describe_workflow_actions"),
        )


async def cfd_preflight_tool(
    backend: Any,
    *,
    action: str,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Unified L0-L1 offline preflight dispatcher (operating point, STEP, oracle, pitfalls, resources)."""
    key = str(action or "").strip().lower()
    kwargs = dict(params or {})
    if key == "describe_workflow_actions":
        return describe_actions()
    if key in PREFLIGHT:
        return await _workflow_call(PREFLIGHT[key], kwargs)
    if key == "inspect_case_fast":
        return await _workflow_call(inspect_case_fast, kwargs)
    if key == "run_bundle":
        try:
            return await asyncio.to_thread(run_preflight_bundle, **kwargs)
        except Exception as exc:
            invalid = isinstance(exc, (ValueError, FileNotFoundError, NotADirectoryError))
            return error_envelope(
                error_code="invalid_arguments" if invalid else "execution_error",
                message=f"{type(exc).__name__}: {exc}",
                error_class="precondition" if invalid else "internal",
                recovery=recovery_directive(
                    "fix_arguments" if invalid else "retry",
                    retryable=not invalid,
                ),
                details={
                    "diagnostic": {
                        "exception": type(exc).__name__,
                        "message": str(exc),
                    }
                },
            )
    dispatch = {
        "convert_operating_point": convert_operating_point_tool,
        "audit_step_geometry": audit_step_geometry_tool,
        "physics_oracle_check": physics_oracle_check_tool,
        "query_pitfalls": query_pitfalls_tool,
        "preflight_resources": preflight_resources_tool,
    }
    fn = dispatch.get(key)
    if fn is None:
        return _invalid_action(
            "cfd_preflight", action, sorted([*dispatch, *PREFLIGHT, "describe_workflow_actions", "inspect_case_fast", "run_bundle"])
        )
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
    if key in AUDIT:
        return await _workflow_call(AUDIT[key], kwargs)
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
        return _invalid_action(
            "cfd_audit_run", action, sorted([*dispatch, *AUDIT, "distill_pitfall"])
        )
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
    if key == "render_figure_suite":
        from omp_platform.render.suite import render_suite
        return await _workflow_call(render_suite, kwargs)
    if key == "compose_publication_figure":
        return compose_publication_figure(**kwargs)
    return _invalid_action(
        "cfd_audit_figure", action, ["audit_figure_vision", "compose_publication_figure", "render_figure_suite"]
    )

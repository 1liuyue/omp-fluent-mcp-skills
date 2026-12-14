"""Surface integrals and flux balance tools."""
from __future__ import annotations

from typing import Any

from . import _report_executor
from .error_receipt import error_envelope, recovery_directive
from .reports import FluxBalanceError, parse_flux_balance, parse_surface_integral

_SURFACE_OPERATIONS = frozenset(
    {
        "area_weighted_avg",
        "mass_weighted_avg",
        "mass_flow_rate",
        "volume_flow_rate",
        "vertex_avg",
        "facet_max",
        "facet_min",
        "facet_avg",
        "integral",
    }
)


def _surface_command(
    operation: str, field: str, surfaces: list[str]
) -> _report_executor.ReportCommand:
    """Map the surface-integral call onto the shared report executor."""

    def build_code(
        arguments: dict[str, Any],
        resolved_domain: str | None,
        domain_discovery: dict[str, Any],
        discovery: dict[str, Any],
    ) -> str:
        del discovery
        report_of_arg = arguments.get("report_of")
        report_of_inactive = (
            isinstance(report_of_arg, dict) and report_of_arg.get("is_active") is False
        )
        call_kwargs = [f"surface_names={surfaces!r}"]
        if not report_of_inactive:
            call_kwargs.append(f"report_of={field!r}")
        if domain_discovery.get("active") is not False:
            call_kwargs.append(f"current_domain={resolved_domain!r}")
        return (
            "solver.settings.results.report.surface_integrals."
            f"{operation}({', '.join(call_kwargs)})"
        )

    def parse(report_text: str) -> dict[str, Any]:
        return parse_surface_integral(report_text, operation=operation, field=field)

    def build_payload(
        parsed: dict[str, Any], context: _report_executor.ReportContext
    ) -> dict[str, Any]:
        return {
            "status": "ok",
            "domain": context.domain,
            "domain_discovery": context.domain_discovery,
            "surface_discovery": context.discovery,
            "weighting": (
                "vertex-average"
                if operation == "vertex_avg"
                else operation.replace("_", "-")
            ),
            "report_type": operation,
            **parsed,
        }

    return _report_executor.ReportCommand(
        path=f"results/report/surface_integrals/{operation}",
        noun="surface",
        discovery_key="surface_discovery",
        selection_argument="surface_names",
        selection_leaf="surface_names",
        domain_argument="current_domain",
        domain_leaf="current_domain",
        inactive_purpose="surface integrals",
        unknown_path_next_step=(
            "use a supported operation: " + ", ".join(sorted(_SURFACE_OPERATIONS))
        ),
        unknown_next_step=(
            "replace the names in 'unknown' with real surface names from "
            "'allowed_values' and re-run"
        ),
        report_failed_next_step=(
            "inspect the solver message; if a surface name is the cause, re-run "
            "with names from 'surface_discovery' and re-check unconfirmed_surfaces"
        ),
        missing_next_step=(
            "inspect 'parsed_values' and 'surface_discovery'; re-run with the "
            "names in 'missing_surfaces' spelled as the solver prints them, or "
            "use the names listed by discovery"
        ),
        report_label="solver report",
        require_units=True,
        build_code=build_code,
        parse=parse,
        build_payload=build_payload,
    )


async def surface_integral_tool(
    backend: Any,
    *,
    operation: str,
    field: str,
    surfaces: list[str],
    domain: str | None = None,
    receipt_run_dir: str | None = None,
) -> dict[str, Any]:
    if operation not in _SURFACE_OPERATIONS or not surfaces:
        next_step = (
            "pass one of "
            + ", ".join(sorted(_SURFACE_OPERATIONS))
            + " and at least one surface name"
        )
        return error_envelope(
            error_code="invalid_arguments",
            message="unsupported operation or empty surfaces",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments", hint=next_step),
            next_step=next_step,
        )
    return await _report_executor.execute_solver_report(
        backend,
        command=_surface_command(operation, field, surfaces),
        requested=list(surfaces),
        domain=domain,
        receipt_run_dir=receipt_run_dir,
        receipt_tool="compute_surface_integral",
    )


async def flux_balance_tool(
    backend: Any,
    *,
    surface_flows: dict[str, float],
    units: str | None = None,
    denominator: str | None = None,
    reference_value: float | None = None,
) -> dict[str, Any]:
    del backend
    try:
        parsed = parse_flux_balance(
            surface_flows,
            units=units,
            denominator=denominator,
            reference_value=reference_value,
        )
    except FluxBalanceError as exc:
        return error_envelope(
            error_code=exc.error_code,
            message=str(exc),
            error_class="precondition",
            recovery=recovery_directive("fix_arguments", hint=exc.next_step),
            next_step=exc.next_step,
            **exc.details,
        )
    return {
        "status": "ok",
        "provenance": "caller-supplied surface values; not verified against a solver",
        **parsed,
    }

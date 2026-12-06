"""Surface integrals, domain resolution and flux balance tools."""
from __future__ import annotations

import inspect
from typing import Any

from .receipts import persist_measurement
from .reports import FluxBalanceError, parse_flux_balance, parse_surface_integral
from ._helpers import busy_from_exception, busy_from_result

_UPSTREAM_ALLOWED_VALUES_CAP = 25


def _domain_discovery(argument: dict[str, Any] | None) -> dict[str, Any]:
    """Describe whether the live domain list is complete enough to default."""
    listed = [str(name) for name in ((argument or {}).get("allowed_values") or [])]
    complete = bool(listed) and len(listed) < _UPSTREAM_ALLOWED_VALUES_CAP
    if not listed:
        evidence = "no domain allowed_values were returned, so mixture is not assumed"
    elif complete:
        evidence = "domain list is shorter than the upstream allowed_values cap"
    else:
        evidence = "domain list is at the upstream cap and may be truncated"
    return {
        "listed": listed,
        "listed_count": len(listed),
        "complete": complete,
        "evidence": evidence,
    }


async def _resolve_domain(
    backend: Any,
    path: str,
    argument: dict[str, Any] | None,
    requested: str | None,
    *,
    leaf: str,
) -> tuple[str | None, dict[str, Any] | None, dict[str, Any]]:
    """Pick a domain only from an explicit name or a complete one-item list."""
    if isinstance(argument, dict) and argument.get("is_active") is False:
        public = {
            "listed_count": 0,
            "complete": True,
            "active": False,
            "evidence": (
                f"{leaf} argument is inactive in this solver (single-phase); "
                "omitted from command"
            ),
        }
        resolved = str(requested) if requested is not None else None
        return resolved, None, public
    discovery = _domain_discovery(argument)
    if not discovery["complete"]:
        refreshed = await _refresh_domain_list(backend, path, leaf)
        if refreshed is not None:
            discovery = refreshed
    listed = list(discovery["listed"])
    public = {key: value for key, value in discovery.items() if key != "listed"}
    if requested is not None:
        name = str(requested)
        if discovery["complete"] and name not in listed:
            return None, {
                "status": "error",
                "error_code": "unknown_domain",
                "message": f"domain {name!r} is not in the complete domain list",
                "allowed_domains": listed,
                "domain_discovery": public,
                "next_step": "pass one of the domains in allowed_domains",
            }, public
        return name, None, public
    if discovery["complete"] and len(listed) == 1:
        return listed[0], None, public
    return None, {
        "status": "error",
        "error_code": "domain_required",
        "message": (
            "domain was omitted and discovery does not show exactly one domain; "
            "mixture is not assumed"
        ),
        "allowed_domains": listed,
        "domain_discovery": public,
        "next_step": (
            "pass domain explicitly; when several domains exist, name the domain "
            "the balance refers to"
        ),
    }, public


async def _refresh_domain_list(
    backend: Any, path: str, leaf: str
) -> dict[str, Any] | None:
    """Return a complete domain discovery from the untruncated query, or None."""
    allowed_path = f"{path}/{leaf}"
    getter = getattr(backend, "get_allowed_values", None)
    if not callable(getter):
        return None
    try:
        full = getter([allowed_path])
        if inspect.isawaitable(full):
            full = await full
    except Exception as exc:  # noqa: BLE001 - incomplete discovery, not a guessed domain
        if busy_from_exception(exc) is not None:
            raise
        return {
            "listed": [],
            "listed_count": 0,
            "complete": False,
            "evidence": (
                "domain allowed_values probe failed: "
                f"{type(exc).__name__}: {exc}"
            ),
        }
    raw = full.get(allowed_path) if isinstance(full, dict) else None
    if not isinstance(raw, list) or not raw:
        return None
    listed = [str(name) for name in raw]
    return {
        "listed": listed,
        "listed_count": len(listed),
        "complete": True,
        "evidence": "untruncated allowed_values query for the domain argument",
    }


async def surface_integral_tool(
    backend: Any,
    *,
    operation: str,
    field: str,
    surfaces: list[str],
    domain: str | None = None,
    receipt_run_dir: str | None = None,
) -> dict[str, Any]:
    allowed = {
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
    if operation not in allowed or not surfaces:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "unsupported operation or empty surfaces",
            "next_step": "pass one of " + ", ".join(sorted(allowed)) + " and at least one surface name",
        }
    path = f"results/report/surface_integrals/{operation}"
    try:
        spec = await backend.get_command_arguments(path)
    except Exception as exc:  # noqa: BLE001 - surfaced to the caller as a structured error
        busy = busy_from_exception(exc)
        if busy is not None:
            return busy
        return {
            "status": "error",
            "error_code": "path_probe_failed",
            "message": f"{type(exc).__name__}: {exc}",
            "next_step": "check the live session and retry once; solver execution is skipped",
        }
    if spec is None:
        return {
            "status": "error",
            "error_code": "unknown_operation_path",
            "message": f"{path} is not a command in this solver",
            "next_step": "use a supported operation: " + ", ".join(sorted(allowed)),
        }
    arguments = spec.get("arguments") or {}
    surface_arg = arguments.get("surface_names") or {}
    try:
        active = await backend.get_active_status([path])
    except Exception as exc:  # noqa: BLE001 - preserve a structured tool response
        busy = busy_from_exception(exc)
        if busy is not None:
            return busy
        return {
            "status": "error",
            "error_code": "path_probe_failed",
            "message": f"{type(exc).__name__}: {exc}",
            "next_step": "check the live session and retry once; solver execution is skipped",
        }
    active_map = active.get("results", active) if isinstance(active, dict) else {}
    command_active = active_map.get(path) if isinstance(active_map, dict) else None
    if command_active is None:
        return {
            "status": "error",
            "error_code": "path_probe_failed",
            "message": f"active status for {path} was not returned",
            "next_step": "check the live session and retry once; solver execution is skipped",
        }
    if command_active is False or surface_arg.get("is_active") is False:
        return {
            "status": "error",
            "error_code": "inactive_path",
            "message": f"{path} is inactive; load case data before requesting surface integrals",
            "path": path,
            "next_step": "read the case data, then re-run this tool",
        }
    resolved_domain, domain_error, domain_discovery = await _resolve_domain(
        backend,
        path,
        arguments.get("current_domain") if isinstance(arguments, dict) else None,
        domain,
        leaf="current_domain",
    )
    if domain_error is not None:
        return domain_error

    discovery = await _surface_discovery(backend, path, surface_arg)
    listed = discovery.pop("listed")
    unknown = [name for name in surfaces if discovery["complete"] and name not in listed]
    if unknown:
        return {
            "status": "error",
            "error_code": "unknown_surface",
            "message": "surface names are not present in this case",
            "unknown": unknown,
            "allowed_values": listed,
            "surface_discovery": discovery,
            "next_step": (
                "replace the names in 'unknown' with real surface names from "
                "'allowed_values' and re-run"
            ),
        }
    unconfirmed = [name for name in surfaces if name not in listed]

    report_of_arg = arguments.get("report_of") if isinstance(arguments, dict) else None
    report_of_inactive = (
        isinstance(report_of_arg, dict) and report_of_arg.get("is_active") is False
    )
    call_kwargs = [f"surface_names={surfaces!r}"]
    if not report_of_inactive:
        call_kwargs.append(f"report_of={field!r}")
    if domain_discovery.get("active") is not False:
        call_kwargs.append(f"current_domain={resolved_domain!r}")
    code = (
        "solver.settings.results.report.surface_integrals."
        f"{operation}({', '.join(call_kwargs)})"
    )
    validation = await _validate_before_run(backend, code)
    if validation is not None:
        return {
            "status": "error",
            **validation,
            "code": code,
            "surface_discovery": discovery,
        }
    result = await backend.run_code(code)
    if result.status != "ok":
        busy = busy_from_result(result)
        if busy is not None:
            return busy
        return {
            "status": "error",
            "error_code": result.error_code or "report_failed",
            "message": result.message or result.stderr,
            "requested_surfaces": list(surfaces),
            "unconfirmed_surfaces": unconfirmed,
            "surface_discovery": discovery,
            "next_step": (
                "inspect the solver message; if a surface name is the cause, re-run "
                "with names from 'surface_discovery' and re-check unconfirmed_surfaces"
            ),
        }
    parsed = parse_surface_integral(result.stdout, operation=operation, field=field)
    if parsed.get("non_finite_lines"):
        return {
            "status": "error",
            "error_code": "result_not_finite",
            "message": "the solver report contains NaN or Inf; this is not a usable measurement",
            "non_finite_lines": parsed["non_finite_lines"],
            "surface_discovery": discovery,
        }
    if not parsed.get("units"):
        return {
            "status": "error",
            "error_code": "result_incomplete",
            "message": "the solver report has no units; refusing to return an unlabelled value",
            "requested_surfaces": list(surfaces),
            "reported_surfaces": [str(row["surface"]) for row in parsed.get("values", [])],
            "missing_surfaces": list(surfaces),
            "evidence": "solver-report-empty" if not result.stdout.strip() else "solver-report-missing-units",
            "parsed_values": parsed.get("values"),
            "surface_discovery": discovery,
        }
    requested = [str(name) for name in surfaces]
    reported = [str(entry["surface"]) for entry in parsed.get("values", [])]
    reported_keys = {name.strip().lower() for name in reported}
    missing = [name for name in requested if name.strip().lower() not in reported_keys]
    if missing:
        if not result.stdout.strip():
            evidence = "solver-report-empty"
        elif not reported:
            evidence = "solver-report-no-rows"
        else:
            evidence = "solver-report-missing-row"
        return {
            "status": "error",
            "error_code": "result_incomplete",
            "message": (
                "the solver report does not contain a parsed row for every requested "
                "surface; an incomplete report is a failed measurement, never ok"
            ),
            "requested_surfaces": requested,
            "reported_surfaces": reported,
            "missing_surfaces": missing,
            "evidence": evidence,
            "parsed_values": parsed.get("values"),
            "surface_discovery": discovery,
            "next_step": (
                "inspect 'parsed_values' and 'surface_discovery'; re-run with the "
                "names in 'missing_surfaces' spelled as the solver prints them, or "
                "use the names listed by discovery"
            ),
        }
    return persist_measurement(receipt_run_dir, "compute_surface_integral", {
        "status": "ok",
        "domain": resolved_domain,
        "domain_discovery": domain_discovery,
        "surface_discovery": discovery,
        "weighting": "vertex-average" if operation == "vertex_avg" else operation.replace("_", "-"),
        "report_type": operation,
        **parsed,
    })


async def _surface_discovery(backend: Any, path: str, surface_arg: dict[str, Any], *, leaf: str = "surface_names") -> dict[str, Any]:
    """Describe how complete the surface-name discovery actually is."""
    listed = [str(name) for name in (surface_arg.get("allowed_values") or [])]
    discovery: dict[str, Any] = {
        "source": "get_command_arguments.allowed_values",
        "listed": listed,
        "listed_count": len(listed),
        "truncation_limit": _UPSTREAM_ALLOWED_VALUES_CAP,
        "complete": len(listed) < _UPSTREAM_ALLOWED_VALUES_CAP,
        "evidence": (
            "list shorter than the upstream allowed_values cap, so the enumeration is complete"
            if len(listed) < _UPSTREAM_ALLOWED_VALUES_CAP
            else (
                "list length equals the upstream allowed_values cap, so the enumeration "
                "may be truncated; absent names are checked against the solver report instead"
            )
        ),
    }
    if discovery["complete"]:
        return discovery

    allowed_path = f"{path}/{leaf}"
    getter = getattr(backend, "get_allowed_values", None)
    if callable(getter):
        try:
            full = getter([allowed_path])
            if inspect.isawaitable(full):
                full = await full
        except Exception:  # noqa: BLE001 - fall back to the capped list
            full = None
        raw = full.get(allowed_path) if isinstance(full, dict) else None
        values = [str(name) for name in raw] if isinstance(raw, list) and raw else []
        if values:
            return {
                "source": "get_allowed_values",
                "listed": values,
                "listed_count": len(values),
                "truncation_limit": None,
                "complete": True,
                "evidence": "untruncated allowed_values query for the same settings path",
            }
    return discovery


async def _validate_before_run(backend: Any, code: str) -> dict[str, Any] | None:
    """Run the shared ``validate_code`` seam; ``None`` means execution is allowed."""
    validator = getattr(backend, "validate_code", None)
    if not callable(validator):
        return {
            "error_code": "validation_unavailable",
            "message": "backend does not expose validate_code; solver execution is skipped",
            "next_step": "use a backend that implements the validate_code seam",
        }
    try:
        outcome = await validator(code)
    except Exception as exc:  # noqa: BLE001 - a broken validator blocks execution
        busy = busy_from_exception(exc)
        if busy is not None:
            return busy
        return {
            "error_code": "validation_failed",
            "message": f"validate_code raised {type(exc).__name__}: {exc}",
            "next_step": "fix validation first; solver execution is skipped until validate_code passes",
        }
    if getattr(outcome, "status", None) == "ok":
        return None
    return {
        "error_code": "validation_failed",
        "message": getattr(outcome, "message", None) or "validate_code rejected the generated call",
        "validation_error_code": getattr(outcome, "error_code", None),
        "warnings": list(getattr(outcome, "warnings", []) or []),
        "next_step": (
            "correct the generated command path with find_api/probe_path; "
            "solver execution is skipped until validate_code passes"
        ),
    }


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
        return {
            "status": "error",
            "error_code": exc.error_code,
            "message": str(exc),
            "next_step": exc.next_step,
            **exc.details,
        }
    return {
        "status": "ok",
        "provenance": "caller-supplied surface values; not verified against a solver",
        **parsed,
    }

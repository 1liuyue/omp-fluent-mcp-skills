"""Shared execution seam for solver-native report tools.

``compute_surface_integral`` and ``compute_boundary_flux`` run the same
sequence: probe the command spec, confirm the command and its selection
argument are active, resolve the domain, discover the selectable names,
validate the generated call, run it, parse the printed report, prove every
requested name has a row, and persist one receipt. This module owns that
sequence; each tool only supplies the command path, its argument mapping and
a parse callback.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from typing import Any, Callable

from ._helpers import busy_from_exception, busy_from_result
from .error_receipt import error_envelope, recovery_directive
from .receipts import persist_measurement

_UPSTREAM_ALLOWED_VALUES_CAP = 25
_PROBE_FAILED_NEXT_STEP = "check the live session and retry once; solver execution is skipped"


@dataclass
class ReportContext:
    """What one executed report knows when its success payload is built."""

    domain: str | None
    domain_discovery: dict[str, Any]
    discovery: dict[str, Any]
    result: Any
    report_text: str = ""


class ReportRunFailed(Exception):
    """A structured tool response the runner wants returned verbatim."""

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__(payload.get("message", "report run failed"))
        self.payload = payload


@dataclass(frozen=True)
class ReportCommand:
    """Everything one report tool differs by; the executor owns the rest."""

    path: str
    noun: str
    discovery_key: str
    selection_argument: str
    selection_leaf: str
    domain_argument: str
    domain_leaf: str
    inactive_purpose: str
    unknown_path_next_step: str
    unknown_next_step: str
    report_failed_next_step: str
    missing_next_step: str
    report_label: str
    build_code: Callable[[dict[str, Any], str | None, dict[str, Any], dict[str, Any]], str]
    parse: Callable[[str], dict[str, Any]]
    build_payload: Callable[[dict[str, Any], ReportContext], dict[str, Any]]
    require_units: bool = False
    empty_selection_is_unconfirmed: bool = False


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


async def resolve_domain(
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
            return None, error_envelope(
                error_code="unknown_domain",
                message=f"domain {name!r} is not in the complete domain list",
                error_class="precondition",
                recovery=recovery_directive(
                    "fix_arguments", hint="pass one of the domains in allowed_domains"
                ),
                allowed_domains=listed,
                domain_discovery=public,
                next_step="pass one of the domains in allowed_domains",
            ), public
        return name, None, public
    if discovery["complete"] and len(listed) == 1:
        return listed[0], None, public
    next_step = (
        "pass domain explicitly; when several domains exist, name the domain "
        "the balance refers to"
    )
    return None, error_envelope(
        error_code="domain_required",
        message=(
            "domain was omitted and discovery does not show exactly one domain; "
            "mixture is not assumed"
        ),
        error_class="precondition",
        recovery=recovery_directive("fix_arguments", hint=next_step),
        allowed_domains=listed,
        domain_discovery=public,
        next_step=next_step,
    ), public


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


async def discover_surfaces(
    backend: Any,
    path: str,
    argument: dict[str, Any],
    *,
    leaf: str = "surface_names",
) -> dict[str, Any]:
    """Describe how complete the selectable-name discovery actually is."""
    listed = [str(name) for name in (argument.get("allowed_values") or [])]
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


async def validate_before_run(backend: Any, code: str) -> dict[str, Any] | None:
    """Run the shared ``validate_code`` seam; ``None`` means execution is allowed."""
    validator = getattr(backend, "validate_code", None)
    if not callable(validator):
        return error_envelope(
            error_code="validation_unavailable",
            message="backend does not expose validate_code; solver execution is skipped",
            error_class="unavailable",
            recovery=recovery_directive("fix_arguments"),
            next_step="use a backend that implements the validate_code seam",
        )
    try:
        outcome = await validator(code)
    except Exception as exc:  # noqa: BLE001 - a broken validator blocks execution
        busy = busy_from_exception(exc)
        if busy is not None:
            return busy
        return error_envelope(
            error_code="validation_failed",
            message=f"validate_code raised {type(exc).__name__}: {exc}",
            error_class="validation",
            recovery=recovery_directive("fix_arguments"),
            details={
                "diagnostic": {
                    "exception": type(exc).__name__,
                    "message": str(exc),
                }
            },
            next_step=(
                "fix validation first; solver execution is skipped until validate_code passes"
            ),
        )
    if getattr(outcome, "status", None) == "ok":
        return None
    next_step = (
        "correct the generated command path with find_api/probe_path; "
        "solver execution is skipped until validate_code passes"
    )
    return error_envelope(
        error_code="validation_failed",
        message=getattr(outcome, "message", None) or "validate_code rejected the generated call",
        error_class="validation",
        recovery=recovery_directive("fix_arguments", hint=next_step),
        validation_error_code=getattr(outcome, "error_code", None),
        warnings=list(getattr(outcome, "warnings", []) or []),
        next_step=next_step,
    )


def _probe_failure(exc: BaseException) -> dict[str, Any]:
    return error_envelope(
        error_code="path_probe_failed",
        message=f"{type(exc).__name__}: {exc}",
        error_class="probe",
        recovery=recovery_directive(
            "retry", retryable=True, hint=_PROBE_FAILED_NEXT_STEP
        ),
        next_step=_PROBE_FAILED_NEXT_STEP,
    )


async def _command_spec(backend: Any, path: str) -> tuple[Any, dict[str, Any] | None]:
    try:
        return await backend.get_command_arguments(path), None
    except Exception as exc:  # noqa: BLE001 - surfaced to the caller as a structured error
        busy = busy_from_exception(exc)
        if busy is not None:
            return None, busy
        return None, _probe_failure(exc)


async def _active_status(
    backend: Any, path: str
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        active = await backend.get_active_status([path])
    except Exception as exc:  # noqa: BLE001 - preserve a structured tool response
        busy = busy_from_exception(exc)
        if busy is not None:
            return None, busy
        return None, _probe_failure(exc)
    active_map = active.get("results", active) if isinstance(active, dict) else {}
    if not isinstance(active_map, dict) or active_map.get(path) is None:
        return None, error_envelope(
            error_code="path_probe_failed",
            message=f"active status for {path} was not returned",
            error_class="probe",
            recovery=recovery_directive(
                "retry", retryable=True, hint=_PROBE_FAILED_NEXT_STEP
            ),
            next_step=_PROBE_FAILED_NEXT_STEP,
        )
    return active_map, None


def _missing_row_payload(
    command: ReportCommand,
    parsed: dict[str, Any],
    discovery: dict[str, Any],
    requested: list[str],
    reported: list[str],
    missing: list[str],
    report_text: str,
) -> dict[str, Any]:
    if not report_text.strip():
        evidence = "solver-report-empty"
    elif not reported:
        evidence = "solver-report-no-rows"
    else:
        evidence = "solver-report-missing-row"
    plural = f"{command.noun}s"
    return error_envelope(
        error_code="result_incomplete",
        message=(
            f"the {command.report_label} does not contain a parsed row for every "
            f"requested {command.noun}; an incomplete report is a failed measurement, never ok"
        ),
        error_class="integrity",
        recovery=recovery_directive(
            "retry", retryable=True, hint=command.missing_next_step
        ),
        **{
            f"requested_{plural}": requested,
            f"reported_{plural}": reported,
            f"missing_{plural}": missing,
        },
        evidence=evidence,
        parsed_values=parsed.get("values"),
        **{command.discovery_key: discovery},
        next_step=command.missing_next_step,
    )


async def execute_solver_report(
    backend: Any,
    *,
    command: ReportCommand,
    requested: list[str],
    domain: str | None = None,
    receipt_run_dir: str | None = None,
    receipt_tool: str,
    prepare: Callable[[], None] | None = None,
    cleanup: Callable[[], None] | None = None,
    read_report: Callable[[Any, ReportContext], str] | None = None,
) -> dict[str, Any]:
    """Run one solver-native report through the shared evidence sequence.

    ``prepare``/``cleanup`` bracket execution for tools that hand the solver a
    temporary file; ``read_report`` turns the solver result into the report
    text (stdout by default). Every early return is a structured error that
    preserves the tool's existing error codes.
    """
    path = command.path
    spec, error = await _command_spec(backend, path)
    if error is not None:
        return error
    if spec is None:
        return error_envelope(
            error_code="unknown_operation_path",
            message=f"{path} is not a command in this solver",
            error_class="precondition",
            recovery=recovery_directive(
                "fix_arguments", hint=command.unknown_path_next_step
            ),
            next_step=command.unknown_path_next_step,
        )
    arguments = spec.get("arguments") or {}
    selection_argument = arguments.get(command.selection_argument) or {}
    active_map, error = await _active_status(backend, path)
    if error is not None:
        return error
    command_active = active_map.get(path)
    if command_active is False or selection_argument.get("is_active") is False:
        return error_envelope(
            error_code="inactive_path",
            message=(
                f"{path} is inactive; load case data before requesting "
                f"{command.inactive_purpose}"
            ),
            error_class="precondition",
            recovery=recovery_directive(
                "fix_arguments",
                hint="read the case data, then re-run this tool",
            ),
            path=path,
            next_step="read the case data, then re-run this tool",
        )
    resolved_domain, domain_error, domain_discovery = await resolve_domain(
        backend,
        path,
        arguments.get(command.domain_argument),
        domain,
        leaf=command.domain_leaf,
    )
    if domain_error is not None:
        return domain_error
    discovery = await discover_surfaces(
        backend, path, selection_argument, leaf=command.selection_leaf
    )
    listed = discovery.pop("listed")
    if command.empty_selection_is_unconfirmed and not listed:
        discovery["complete"] = False
        discovery["evidence"] = (
            f"{command.noun}s argument returned no allowed_values, so names are not "
            "rejected as absent; the parsed report decides"
        )
    unknown = [
        name for name in requested if discovery["complete"] and name not in listed
    ]
    if unknown:
        return error_envelope(
            error_code="unknown_surface",
            message=f"{command.noun} names are not present in this case",
            error_class="precondition",
            recovery=recovery_directive(
                "fix_arguments", hint=command.unknown_next_step
            ),
            unknown=unknown,
            allowed_values=listed,
            **{command.discovery_key: discovery},
            next_step=command.unknown_next_step,
        )
    unconfirmed = [name for name in requested if name not in listed]

    try:
        if prepare is not None:
            prepare()
        code = command.build_code(
            arguments, resolved_domain, domain_discovery, discovery
        )
        validation = await validate_before_run(backend, code)
        if validation is not None:
            return {
                "status": "error",
                **validation,
                "code": code,
                command.discovery_key: discovery,
            }
        result = await backend.run_code(code)
        if result.status != "ok":
            busy = busy_from_result(result)
            if busy is not None:
                return busy
            plural = f"{command.noun}s"
            return error_envelope(
                error_code=result.error_code or "report_failed",
                message=result.message or result.stderr or "solver report failed",
                error_class="internal",
                recovery=recovery_directive(
                    "retry", retryable=True, hint=command.report_failed_next_step
                ),
                details={
                    "diagnostic": {
                        "stderr": getattr(result, "stderr", None) or "",
                        "upstream_error_code": result.error_code,
                    }
                },
                **{
                    f"requested_{plural}": list(requested),
                    f"unconfirmed_{plural}": unconfirmed,
                },
                **{command.discovery_key: discovery},
                next_step=command.report_failed_next_step,
            )
        context = ReportContext(
            domain=resolved_domain,
            domain_discovery=domain_discovery,
            discovery=discovery,
            result=result,
        )
        try:
            context.report_text = (
                read_report(result, context) if read_report is not None else result.stdout
            )
        except ReportRunFailed as exc:
            return exc.payload
    finally:
        if cleanup is not None:
            cleanup()

    parsed = command.parse(context.report_text)
    if parsed.get("non_finite_lines"):
        return error_envelope(
            error_code="result_not_finite",
            message=(
                f"the {command.report_label} contains NaN or Inf; "
                "this is not a usable measurement"
            ),
            error_class="integrity",
            recovery=recovery_directive("fix_arguments"),
            non_finite_lines=parsed["non_finite_lines"],
            **{command.discovery_key: discovery},
        )
    requested_names = [str(name) for name in requested]
    reported = [str(entry["surface"]) for entry in parsed.get("values", [])]
    reported_keys = {name.strip().lower() for name in reported}
    missing = [
        name for name in requested_names if name.strip().lower() not in reported_keys
    ]
    plural = f"{command.noun}s"
    if command.require_units and not parsed.get("units"):
        return error_envelope(
            error_code="result_incomplete",
            message="the solver report has no units; refusing to return an unlabelled value",
            error_class="integrity",
            recovery=recovery_directive("fix_arguments"),
            **{
                f"requested_{plural}": requested_names,
                f"reported_{plural}": reported,
                f"missing_{plural}": list(requested_names),
            },
            evidence=(
                "solver-report-empty"
                if not context.report_text.strip()
                else "solver-report-missing-units"
            ),
            parsed_values=parsed.get("values"),
            **{command.discovery_key: discovery},
        )
    if missing:
        return _missing_row_payload(
            command, parsed, discovery, requested_names, reported, missing,
            context.report_text,
        )
    payload = command.build_payload(parsed, context)
    return persist_measurement(receipt_run_dir, receipt_tool, payload)

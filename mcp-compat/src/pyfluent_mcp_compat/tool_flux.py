"""Boundary flux report tool — solver-native mass-flow measurement."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import tempfile
from typing import Any

from ansys.fluent.mcp.common.file_handlers import normalize_path_for_fluent

from . import _report_executor
from .error_receipt import error_envelope, recovery_directive
from .metrics_bus import decode_report_bytes
from .reports import parse_surface_integral


_ALLOWED_FLUX_TYPES = frozenset(
    {
        "mass_flow",
        "heat_transfer",
        "heat_transfer_sensible",
        "radiation_heat_transfer",
        "electric_current",
    }
)


async def boundary_flux_tool(
    backend: Any,
    *,
    zones: list[str],
    flux_type: str = "mass_flow",
    domain: str | None = None,
    receipt_run_dir: str | None = None,
    prefer_file: bool = False,
) -> dict[str, Any]:
    """Run a solver-native Flux Report (mass_flow, heat_transfer, etc.); optionally save a receipt."""
    flux_key = str(flux_type or "mass_flow").strip().lower().replace("-", "_")
    if flux_key not in _ALLOWED_FLUX_TYPES:
        return error_envelope(
            error_code="invalid_arguments",
            message=f"unsupported flux_type {flux_type!r}; must be one of {sorted(_ALLOWED_FLUX_TYPES)}",
            error_class="precondition",
            recovery=recovery_directive(
                "fix_arguments", hint="pass one of allowed_values"
            ),
            allowed_values=sorted(_ALLOWED_FLUX_TYPES),
        )
    if not zones:
        return error_envelope(
            error_code="invalid_arguments",
            message="zones must name at least one boundary",
            error_class="precondition",
            recovery=recovery_directive("fix_arguments"),
            next_step="pass the boundary zone names the flux report should print",
        )
    path = f"results/report/fluxes/{flux_key}"
    write_file = bool(prefer_file)
    state: dict[str, Any] = {"path": None, "fluent_path": None, "file_sha256": None}

    def prepare() -> None:
        if not write_file:
            return
        handle = tempfile.NamedTemporaryFile(suffix=".txt", delete=False)
        handle.close()
        state["path"] = Path(handle.name)
        state["fluent_path"] = normalize_path_for_fluent(str(state["path"]))

    def cleanup() -> None:
        tmp_path = state["path"]
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    def build_code(
        arguments: dict[str, Any],
        resolved_domain: str | None,
        domain_discovery: dict[str, Any],
        discovery: dict[str, Any],
    ) -> str:
        del arguments, discovery
        if write_file:
            write_args = (
                f"write_to_file=True, file_name={state['fluent_path']!r}"
            )
        else:
            write_args = "write_to_file=False"
        if domain_discovery.get("active") is False:
            return (
                f"solver.settings.results.report.fluxes.{flux_key}("
                f"zones={zones!r}, {write_args})"
            )
        return (
            f"solver.settings.results.report.fluxes.{flux_key}("
            f"domain={resolved_domain!r}, zones={zones!r}, {write_args})"
        )

    def read_report(
        result: Any, context: _report_executor.ReportContext
    ) -> str:
        if not write_file:
            return result.stdout
        try:
            raw_bytes = state["path"].read_bytes()
        except OSError as exc:
            raise _report_executor.ReportRunFailed(
                error_envelope(
                    error_code="report_file_missing",
                    message=(
                        "flux report file could not be read: "
                        f"{type(exc).__name__}: {exc}"
                    ),
                    error_class="output",
                    recovery=recovery_directive(
                        "retry",
                        retryable=True,
                        hint="verify solver write permissions or retry with prefer_file=False",
                    ),
                    requested_zones=list(zones),
                    zone_discovery=context.discovery,
                    next_step=(
                        "verify solver write permissions or retry with "
                        "prefer_file=False"
                    ),
                )
            ) from exc
        state["file_sha256"] = hashlib.sha256(raw_bytes).hexdigest()
        return decode_report_bytes(raw_bytes)[0]

    def parse(report_text: str) -> dict[str, Any]:
        return parse_surface_integral(
            report_text,
            operation=flux_key,
            field=flux_key.replace("_", "-"),
        )

    def build_payload(
        parsed: dict[str, Any], context: _report_executor.ReportContext
    ) -> dict[str, Any]:
        source_channel = "flux_file" if write_file else "flux_stdout"
        record = _flux_report_record(
            parsed,
            domain=context.domain,
            command=path,
            write_to_file=write_file,
            source_channel=source_channel,
        )
        payload: dict[str, Any] = {
            "status": "ok",
            "accuracy": "flux-report",
            "source_channel": source_channel,
            "precision": "double",
            "command": path,
            "write_to_file": write_file,
            "domain": context.domain,
            "domain_discovery": context.domain_discovery,
            "zone_discovery": context.discovery,
            "stdout_sha256": hashlib.sha256(
                context.report_text.encode("utf-8")
            ).hexdigest(),
            "record": record,
            **parsed,
        }
        if state["file_sha256"] is not None:
            payload["file_sha256"] = state["file_sha256"]
        return payload

    command = _report_executor.ReportCommand(
        path=path,
        noun="zone",
        discovery_key="zone_discovery",
        selection_argument="zones",
        selection_leaf="zones",
        domain_argument="domain",
        domain_leaf="domain",
        inactive_purpose="a flux report",
        unknown_path_next_step=(
            "use a solver that exposes " + path.replace("/", ".")
        ),
        unknown_next_step="replace the names in 'unknown' with zones from 'allowed_values'",
        report_failed_next_step=(
            "inspect the solver message and re-run with zones the report prints"
        ),
        missing_next_step=(
            "re-run with the zone names the solver prints, or inspect parsed_values"
        ),
        report_label="flux report",
        empty_selection_is_unconfirmed=True,
        build_code=build_code,
        parse=parse,
        build_payload=build_payload,
    )
    return await _report_executor.execute_solver_report(
        backend,
        command=command,
        requested=list(zones),
        domain=domain,
        receipt_run_dir=receipt_run_dir,
        receipt_tool="compute_boundary_flux",
        prepare=prepare,
        cleanup=cleanup,
        read_report=read_report,
    )


def _flux_report_record(
    parsed: dict[str, Any],
    *,
    domain: str | None,
    command: str,
    write_to_file: bool = False,
    source_channel: str = "flux_stdout",
) -> dict[str, Any]:
    """Measurement record a conservation file can cite. No denominator."""
    surfaces: list[dict[str, Any]] = []
    for entry in parsed.get("values") or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("surface")
        value = entry.get("value")
        if isinstance(name, str) and name.strip() and _is_finite(value):
            surfaces.append({"name": name, "value": float(value)})
    recomputed = sum(float(row["value"]) for row in surfaces)
    reported = parsed.get("net")
    if _is_finite(reported):
        reported_net: float | None = float(reported)
        difference: float | None = reported_net - recomputed
    else:
        reported_net = None
        difference = None
    return {
        "accuracy": "flux-report",
        "source_channel": source_channel,
        "precision": "double",
        "command": command,
        "write_to_file": write_to_file,
        "domain": domain,
        "units": parsed.get("units"),
        "surfaces": surfaces,
        "reported_net": reported_net,
        "recomputed_net": recomputed,
        "net_difference": difference,
    }


def _is_finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))

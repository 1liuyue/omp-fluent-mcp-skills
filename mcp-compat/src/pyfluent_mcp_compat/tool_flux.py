"""Boundary flux report tool — solver-native mass-flow measurement."""
from __future__ import annotations

import hashlib
import math
from pathlib import Path
import tempfile
from typing import Any

from ansys.fluent.mcp.common.file_handlers import normalize_path_for_fluent

from .metrics_bus import decode_report_bytes
from .receipts import persist_measurement
from .reports import parse_surface_integral
from ._helpers import busy_from_exception, busy_from_result
from .tool_surface import _resolve_domain, _surface_discovery, _validate_before_run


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
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": f"unsupported flux_type {flux_type!r}; must be one of {sorted(_ALLOWED_FLUX_TYPES)}",
            "allowed_values": sorted(_ALLOWED_FLUX_TYPES),
        }
    if not zones:
        return {
            "status": "error",
            "error_code": "invalid_arguments",
            "message": "zones must name at least one boundary",
            "next_step": "pass the boundary zone names the flux report should print",
        }
    path = f"results/report/fluxes/{flux_key}"
    try:
        spec = await backend.get_command_arguments(path)
    except Exception as exc:  # noqa: BLE001 - structured tool error, no solver call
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
            "next_step": "use a solver that exposes results.report.fluxes.mass_flow",
        }
    arguments = spec.get("arguments") or {}
    zone_arg = arguments.get("zones") or {}
    try:
        active = await backend.get_active_status([path])
    except Exception as exc:  # noqa: BLE001 - structured tool error, no solver call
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
    if command_active is False or zone_arg.get("is_active") is False:
        return {
            "status": "error",
            "error_code": "inactive_path",
            "message": f"{path} is inactive; load case data before requesting a flux report",
            "path": path,
            "next_step": "read the case data, then re-run this tool",
        }
    resolved_domain, domain_error, domain_discovery = await _resolve_domain(
        backend,
        path,
        arguments.get("domain") if isinstance(arguments, dict) else None,
        domain,
        leaf="domain",
    )
    if domain_error is not None:
        return domain_error
    discovery = await _surface_discovery(backend, path, zone_arg, leaf="zones")
    listed = discovery.pop("listed")
    if not listed:
        discovery["complete"] = False
        discovery["evidence"] = (
            "zones argument returned no allowed_values, so names are not rejected "
            "as absent; the parsed report decides"
        )
    unknown = [name for name in zones if discovery["complete"] and name not in listed]
    if unknown:
        return {
            "status": "error",
            "error_code": "unknown_surface",
            "message": "zone names are not present in this case",
            "unknown": unknown,
            "allowed_values": listed,
            "zone_discovery": discovery,
            "next_step": "replace the names in 'unknown' with zones from 'allowed_values'",
        }
    unconfirmed = [name for name in zones if name not in listed]
    tmp_path: Path | None = None
    tmp_fluent: str | None = None
    if prefer_file:
        handle = tempfile.NamedTemporaryFile(suffix=".txt", delete=False)
        handle.close()
        tmp_path = Path(handle.name)
        tmp_fluent = normalize_path_for_fluent(str(tmp_path))
        write_args = f"write_to_file=True, file_name={tmp_fluent!r}"
    else:
        write_args = "write_to_file=False"

    if domain_discovery.get("active") is False:
        code = (
            f"solver.settings.results.report.fluxes.{flux_key}("
            f"zones={zones!r}, {write_args})"
        )
    else:
        code = (
            f"solver.settings.results.report.fluxes.{flux_key}("
            f"domain={resolved_domain!r}, zones={zones!r}, {write_args})"
        )
    validation = await _validate_before_run(backend, code)
    if validation is not None:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        return {"status": "error", **validation, "code": code, "zone_discovery": discovery}

    file_sha256: str | None = None
    try:
        result = await backend.run_code(code)
        if result.status != "ok":
            busy = busy_from_result(result)
            if busy is not None:
                return busy
            return {
                "status": "error",
                "error_code": result.error_code or "report_failed",
                "message": result.message or result.stderr,
                "requested_zones": list(zones),
                "unconfirmed_zones": unconfirmed,
                "zone_discovery": discovery,
                "next_step": "inspect the solver message and re-run with zones the report prints",
            }
        if prefer_file:
            assert tmp_path is not None
            try:
                raw_bytes = tmp_path.read_bytes()
            except OSError as exc:
                return {
                    "status": "error",
                    "error_code": "report_file_missing",
                    "message": f"flux report file could not be read: {type(exc).__name__}: {exc}",
                    "requested_zones": list(zones),
                    "zone_discovery": discovery,
                    "next_step": "verify solver write permissions or retry with prefer_file=False",
                }
            file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            report_text, _ = decode_report_bytes(raw_bytes)
        else:
            report_text = result.stdout
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)

    source_channel = "flux_file" if prefer_file else "flux_stdout"
    parsed = parse_surface_integral(
        report_text,
        operation=flux_key,
        field=flux_key.replace("_", "-"),
    )
    if parsed.get("non_finite_lines"):
        return {
            "status": "error",
            "error_code": "result_not_finite",
            "message": "the flux report contains NaN or Inf; this is not a usable measurement",
            "non_finite_lines": parsed["non_finite_lines"],
            "zone_discovery": discovery,
        }
    requested = [str(name) for name in zones]
    reported = [str(entry["surface"]) for entry in parsed.get("values", [])]
    reported_keys = {name.strip().lower() for name in reported}
    missing = [name for name in requested if name.strip().lower() not in reported_keys]
    if missing:
        if not report_text.strip():
            evidence = "solver-report-empty"
        elif not reported:
            evidence = "solver-report-no-rows"
        else:
            evidence = "solver-report-missing-row"
        return {
            "status": "error",
            "error_code": "result_incomplete",
            "message": (
                "the flux report does not contain a parsed row for every requested "
                "zone; an incomplete report is a failed measurement, never ok"
            ),
            "requested_zones": requested,
            "reported_zones": reported,
            "missing_zones": missing,
            "evidence": evidence,
            "parsed_values": parsed.get("values"),
            "zone_discovery": discovery,
            "next_step": "re-run with the zone names the solver prints, or inspect parsed_values",
        }
    record = _flux_report_record(
        parsed,
        domain=resolved_domain,
        command=path,
        write_to_file=prefer_file,
        source_channel=source_channel,
    )
    payload: dict[str, Any] = {
        "status": "ok",
        "accuracy": "flux-report",
        "source_channel": source_channel,
        "precision": "double",
        "command": path,
        "write_to_file": prefer_file,
        "domain": resolved_domain,
        "domain_discovery": domain_discovery,
        "zone_discovery": discovery,
        "stdout_sha256": hashlib.sha256(report_text.encode("utf-8")).hexdigest(),
        "record": record,
        **parsed,
    }
    if file_sha256 is not None:
        payload["file_sha256"] = file_sha256
    return persist_measurement(receipt_run_dir, "compute_boundary_flux", payload)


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

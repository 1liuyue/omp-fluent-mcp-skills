"""Structured double-precision solver metrics bus with explicit provenance and finiteness checks."""
from __future__ import annotations

import hashlib
import math
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .reports import parse_surface_integral

METRICS_BUS_SCHEMA_VERSION = 1
CHANNEL_PRIORITY = ("report_definition", "flux_file", "flux_stdout", "surface_file", "dpf_offline")


def _is_finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def decode_report_bytes(raw: bytes) -> tuple[str, str]:
    """Decode Fluent report output as UTF-8 first, then Windows GBK without mojibake."""
    for enc in ("utf-8", "gbk"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return raw.decode("gbk", errors="replace"), "gbk+replace"


def _compute_flux_balance(
    surfaces: list[dict[str, Any]],
    reported_net: float | None,
) -> dict[str, Any]:
    recomputed = sum(float(row["value"]) for row in surfaces)
    total_inflow = sum(float(row["value"]) for row in surfaces if float(row["value"]) > 0.0)
    net_diff = (reported_net - recomputed) if reported_net is not None else None
    rel_imbalance = (abs(recomputed) / total_inflow) if total_inflow > 0.0 else None
    return {
        "reported_net": reported_net,
        "recomputed_net": recomputed,
        "net_difference": net_diff,
        "total_inflow": total_inflow if total_inflow > 0.0 else None,
        "relative_imbalance": rel_imbalance,
    }


def parse_flux_report_file(
    path: Path,
    *,
    metric_name: str = "mass_flow",
    operation: str = "mass_flow",
    field: str = "mass-flow",
    source_channel: str = "flux_file",
) -> dict[str, Any]:
    """Parse a Fluent written flux report file into a normalized double-precision metric entry."""
    fp = Path(path)
    raw = fp.read_bytes()
    text, encoding_used = decode_report_bytes(raw)
    parsed = parse_surface_integral(text, operation=operation, field=field)
    non_finite_lines = list(parsed.get("non_finite_lines") or [])

    surfaces: list[dict[str, Any]] = []
    for entry in parsed.get("values") or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("surface")
        val = entry.get("value")
        if isinstance(name, str) and name.strip() and _is_finite(val):
            surfaces.append({"name": name, "value": float(val)})
        else:
            non_finite_lines.append(repr(entry))

    raw_net = parsed.get("net")
    reported_net = float(raw_net) if _is_finite(raw_net) else None
    if raw_net is not None and not _is_finite(raw_net):
        non_finite_lines.append(f"Net={raw_net!r}")

    balance = _compute_flux_balance(surfaces, reported_net)
    finite_ok = bool(surfaces) and not non_finite_lines
    return {
        "metric": metric_name,
        "source_channel": source_channel,
        "precision": "double",
        "units": parsed.get("units") or "",
        "encoding_used": encoding_used,
        "file_path": str(fp),
        "file_sha256": hashlib.sha256(raw).hexdigest(),
        "surfaces": surfaces,
        **balance,
        "finite_ok": finite_ok,
        "non_finite_lines": non_finite_lines,
    }


def _extract_numeric_leaves(obj: Any, *, prefix: str = "") -> tuple[dict[str, float], list[str]]:
    values: dict[str, float] = {}
    bad: list[str] = []
    if isinstance(obj, dict):
        for key, item in obj.items():
            label = str(key).strip()
            nested_prefix = f"{prefix}.{label}" if prefix and label else (label or prefix)
            sub_vals, sub_bad = _extract_numeric_leaves(item, prefix=nested_prefix)
            values.update(sub_vals)
            bad.extend(sub_bad)
    elif isinstance(obj, (list, tuple)):
        if len(obj) == 1:
            return _extract_numeric_leaves(obj[0], prefix=prefix)
        for idx, item in enumerate(obj):
            sub_vals, sub_bad = _extract_numeric_leaves(item, prefix=f"{prefix}[{idx}]" if prefix else str(idx))
            values.update(sub_vals)
            bad.extend(sub_bad)
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        key = prefix or "value"
        if math.isfinite(float(obj)):
            values[key] = float(obj)
        else:
            bad.append(f"{key}={obj!r}")
    elif obj is not None:
        bad.append(f"{prefix or 'value'}={obj!r}")
    return values, bad


def normalize_report_definition_result(
    raw: Any,
    *,
    metric_name: str,
    units: str = "",
    zones: list[str] | None = None,
) -> dict[str, Any]:
    """Normalize a `solution.report_definitions.compute(...)` payload."""
    unwrapped = raw
    if isinstance(unwrapped, list) and len(unwrapped) == 1 and isinstance(unwrapped[0], dict):
        unwrapped = unwrapped[0]
    if isinstance(unwrapped, dict) and metric_name in unwrapped and len(unwrapped) == 1:
        unwrapped = unwrapped[metric_name]

    extracted, bad = _extract_numeric_leaves(unwrapped)
    zone_map: dict[str, float] = {}
    for key, val in extracted.items():
        leaf = key.split(".")[-1]
        zone_map[leaf] = val

    if zones:
        ordered_surfaces = [{"name": z, "value": zone_map[z]} for z in zones if z in zone_map]
    else:
        ordered_surfaces = [{"name": k, "value": v} for k, v in zone_map.items()]

    balance = _compute_flux_balance(ordered_surfaces, reported_net=None)
    finite_ok = bool(ordered_surfaces) and not bad
    return {
        "metric": metric_name,
        "source_channel": "report_definition",
        "precision": "double",
        "units": units,
        "surfaces": ordered_surfaces,
        **balance,
        "finite_ok": finite_ok,
        "non_finite_lines": bad,
    }


def from_boundary_flux_receipt(receipt: dict[str, Any], *, metric_name: str = "mass_flow") -> dict[str, Any]:
    """Convert a `compute_boundary_flux` tool receipt into a normalized metrics-bus entry."""
    rec = receipt.get("record") if isinstance(receipt.get("record"), dict) else {}
    raw_surfaces = rec.get("surfaces") or receipt.get("values") or []
    surfaces: list[dict[str, Any]] = []
    bad: list[str] = list(receipt.get("non_finite_lines") or [])
    for row in raw_surfaces:
        if not isinstance(row, dict):
            continue
        name = row.get("name") or row.get("surface")
        val = row.get("value")
        if isinstance(name, str) and name.strip() and _is_finite(val):
            surfaces.append({"name": name, "value": float(val)})
        else:
            bad.append(repr(row))
    raw_net = rec.get("reported_net") if "reported_net" in rec else receipt.get("net")
    reported_net = float(raw_net) if _is_finite(raw_net) else None
    balance = _compute_flux_balance(surfaces, reported_net)
    return {
        "metric": metric_name,
        "source_channel": str(receipt.get("source_channel") or rec.get("source_channel") or "flux_stdout"),
        "precision": str(receipt.get("precision") or rec.get("precision") or "double"),
        "units": str(rec.get("units") or receipt.get("units") or ""),
        "domain": rec.get("domain", receipt.get("domain")),
        "stdout_sha256": receipt.get("stdout_sha256"),
        "surfaces": surfaces,
        **balance,
        "finite_ok": bool(surfaces) and not bad,
        "non_finite_lines": bad,
    }


def build_metrics_bundle(
    entries: list[dict[str, Any]],
    *,
    case_ref: str | None = None,
    conservation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble and validate a metrics_bus.json bundle with finiteness and channel provenance."""
    non_finite_metrics: list[str] = []
    channels_used: list[str] = []
    for entry in entries:
        channel = str(entry.get("source_channel") or "unknown")
        if channel not in channels_used:
            channels_used.append(channel)
        surfaces = entry.get("surfaces") or []
        all_vals_ok = bool(entry.get("finite_ok", True)) and all(
            _is_finite(row.get("value")) for row in surfaces if isinstance(row, dict)
        )
        if not all_vals_ok or not surfaces:
            non_finite_metrics.append(str(entry.get("metric") or "unnamed"))
    if conservation is None and entries:
        primary = entries[0]
        conservation = {
            "primary_metric": primary.get("metric"),
            "source_channel": primary.get("source_channel"),
            "reported_net": primary.get("reported_net"),
            "recomputed_net": primary.get("recomputed_net"),
            "net_difference": primary.get("net_difference"),
            "relative_imbalance": primary.get("relative_imbalance"),
        }
    return {
        "schema_version": METRICS_BUS_SCHEMA_VERSION,
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "case_ref": case_ref,
        "finite_ok": not non_finite_metrics and bool(entries),
        "non_finite_metrics": non_finite_metrics,
        "channels_used": channels_used,
        "metrics": entries,
        "conservation": conservation,
    }


def _flux_domain_is_active(flux_cmd: Any) -> bool:
    domain_obj = getattr(flux_cmd, "domain", None)
    is_active_fn = getattr(domain_obj, "is_active", None)
    if callable(is_active_fn):
        try:
            return bool(is_active_fn())
        except Exception:  # noqa: BLE001
            return False
    return False


def collect_live_flux_metrics(
    solver: Any,
    zones: list[str],
    *,
    domain: str | None = None,
    output_dir: Path | None = None,
    cross_check_report_def: bool = True,
) -> dict[str, Any]:
    """Collect structured flux metrics from a live PyFluent solver via file output and report definitions."""
    if not zones:
        raise ValueError("zones must contain at least one boundary name")
    flux_cmd = solver.settings.results.report.fluxes.mass_flow
    kwargs: dict[str, Any] = {"zones": list(zones), "write_to_file": True}
    if domain and _flux_domain_is_active(flux_cmd):
        kwargs["domain"] = domain

    created_temp = False
    if output_dir is not None:
        out_dir = Path(output_dir).resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        flux_path = out_dir / "flux_mass_flow.txt"
    else:
        handle = tempfile.NamedTemporaryFile(suffix=".txt", delete=False)
        handle.close()
        flux_path = Path(handle.name)
        created_temp = True

    entries: list[dict[str, Any]] = []
    cross_check: dict[str, Any] | None = None
    try:
        kwargs["file_name"] = flux_path.as_posix()
        flux_cmd(**kwargs)
        flux_entry = parse_flux_report_file(flux_path, metric_name="mass_flow")
        entries.append(flux_entry)

        if cross_check_report_def:
            report_defs = getattr(getattr(solver.settings, "solution", None), "report_definitions", None)
            flux_defs = getattr(report_defs, "flux", None)
            compute_fn = getattr(report_defs, "compute", None)
            if flux_defs is not None and callable(compute_fn):
                def_name = f"omp_bus_{uuid.uuid4().hex[:8]}"
                try:
                    flux_defs[def_name] = {"boundaries": list(zones), "per_zone": True}
                except Exception:  # noqa: BLE001 - try zones key fallback on alternate builds
                    flux_defs[def_name] = {"zones": list(zones), "per_zone": True}
                try:
                    raw_def = compute_fn(report_defs=[def_name])
                    def_entry = normalize_report_definition_result(
                        raw_def,
                        metric_name="mass_flow_report_def",
                        units=flux_entry.get("units", ""),
                        zones=list(zones),
                    )
                    entries.append(def_entry)
                    flux_map = {r["name"]: r["value"] for r in flux_entry["surfaces"]}
                    def_map = {r["name"]: r["value"] for r in def_entry["surfaces"]}
                    shared = sorted(set(flux_map) & set(def_map))
                    max_abs_diff = max((abs(flux_map[k] - def_map[k]) for k in shared), default=None)
                    cross_check = {"matched_zones": len(shared), "max_abs_diff": max_abs_diff}
                finally:
                    try:
                        del flux_defs[def_name]
                    except Exception:  # noqa: BLE001
                        pass
    finally:
        if created_temp:
            flux_path.unlink(missing_ok=True)

    bundle = build_metrics_bundle(entries)
    if cross_check is not None:
        bundle["cross_check"] = cross_check
    return bundle


def write_metrics_bus(bundle: dict[str, Any], out_path: Path) -> Path:
    import json

    target = Path(out_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(bundle, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target

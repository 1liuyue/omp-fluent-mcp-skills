"""Shared Fluent 24.2 SP0 adapter for ReferenceValues and unified MeasurementSpec reports.

Handles write + identical-path readback for `setup.reference_values` and
`solution.report_definitions` (drag, lift, force, moment) plus strict finite-value
evaluation (missing or non-finite values are never coerced to 0).
"""
from __future__ import annotations

import math
from typing import Any

from .shared_boundaries import choice_node, same_value, setting_node

_REF_FIELD_MAP: tuple[tuple[str, str], ...] = (
    ("area_m2", "area"),
    ("density_kg_m3", "density"),
    ("velocity_m_s", "velocity"),
    ("length_m", "length"),
    ("depth_m", "depth"),
    ("temperature_k", "temperature"),
    ("viscosity_pa_s", "viscosity"),
)

_FORCE_GROUP_MAP: dict[str, tuple[str, bool, str]] = {
    "drag": ("drag", False, "Drag Force"),
    "drag_coefficient": ("drag", True, "Drag Coefficient"),
    "lift": ("lift", False, "Lift Force"),
    "lift_coefficient": ("lift", True, "Lift Coefficient"),
    "force": ("force", False, "Force"),
    "moment": ("moment", False, "Moment"),
    "moment_coefficient": ("moment", True, "Moment Coefficient"),
}


def apply_reference_values(
    session: Any,
    ref_values: dict[str, Any] | None,
    *,
    write: bool,
) -> dict[str, float]:
    """Write and read back frozen SI `setup.reference_values`."""
    if not ref_values:
        return {}
    rv = session.settings.setup.reference_values
    observed: dict[str, float] = {}
    for spec_key, fluent_attr in _REF_FIELD_MAP:
        if spec_key not in ref_values or ref_values[spec_key] is None:
            continue
        expected = float(ref_values[spec_key])
        node = getattr(rv, fluent_attr)
        observed[spec_key] = float(setting_node(node, expected, write, f"reference_values.{spec_key}"))
    return observed


def _same_vector(key: str, expected: list[float], actual: Any) -> list[float]:
    if not isinstance(actual, (list, tuple)) or len(actual) != len(expected):
        raise ValueError(f"{key}: expected vector {expected!r}, observed {actual!r}")
    out = []
    for i, (exp, obs) in enumerate(zip(expected, actual, strict=True)):
        same_value(f"{key}[{i}]", float(exp), float(obs))
        out.append(float(obs))
    return out


def configure_force_measurement(
    session: Any,
    name: str,
    spec_entry: dict[str, Any],
    *,
    write: bool,
) -> dict[str, Any]:
    """Create or verify a Fluent force/drag/lift/moment report definition and read back all fields."""
    quantity = str(spec_entry["quantity"])
    if quantity not in _FORCE_GROUP_MAP:
        raise ValueError(f"measurements.{name}: unsupported force quantity {quantity!r}")
    group_name, scaled, output_label = _FORCE_GROUP_MAP[quantity]
    zones = list(spec_entry["zones"])
    if not zones:
        raise ValueError(f"measurements.{name}: empty target zones")

    report_defs = session.settings.solution.report_definitions
    group = getattr(report_defs, group_name)
    existing = set(group.get_object_names())
    if name not in existing:
        if not write:
            raise ValueError(f"measurements.{name}: missing {group_name} report definition on reload")
        group.create(name)
    rd = group[name]

    observed: dict[str, Any] = {"name": name, "group": group_name, "quantity": quantity}

    if group_name == "moment" and hasattr(rd, "report_type"):
        observed["report_type"] = choice_node(rd.report_type, "moment", write, f"measurements.{name}.report_type")

    # Zones (order-insensitive readback)
    if write:
        rd.zones.set_state(zones)
    obs_zones = list(rd.zones.get_state())
    if sorted(obs_zones) != sorted(zones):
        raise ValueError(f"measurements.{name}.zones: expected {sorted(zones)!r}, observed {sorted(obs_zones)!r}")
    observed["zones"] = sorted(obs_zones)

    # Output type (force vs dimensionless coefficient) on Fluent 24.2 SP0 or legacy `scaled`
    if hasattr(rd, "report_output_type"):
        rot = rd.report_output_type
        if hasattr(rot, "allowed_values"):
            observed["report_output_type"] = choice_node(
                rot, output_label, write, f"measurements.{name}.report_output_type"
            )
        else:
            observed["report_output_type"] = setting_node(
                rot, output_label, write, f"measurements.{name}.report_output_type"
            )
        observed["scaled"] = bool(scaled)
    elif hasattr(rd, "scaled"):
        observed["scaled"] = setting_node(rd.scaled, bool(scaled), write, f"measurements.{name}.scaled")

    if hasattr(rd, "per_zone") and "per_zone" in spec_entry:
        observed["per_zone"] = setting_node(
            rd.per_zone, bool(spec_entry["per_zone"]), write, f"measurements.{name}.per_zone"
        )

    # Direction vector or moment center + axis
    if group_name == "moment":
        center = [float(x) for x in spec_entry["moment_center_m"]]
        axis = [float(x) for x in spec_entry["moment_axis"]]
        if write:
            rd.mom_center.set_state(center)
            rd.mom_axis.set_state(axis)
        observed["moment_center_m"] = _same_vector(
            f"measurements.{name}.moment_center_m", center, rd.mom_center.get_state()
        )
        observed["moment_axis"] = _same_vector(
            f"measurements.{name}.moment_axis", axis, rd.mom_axis.get_state()
        )
    else:
        vec = [float(x) for x in spec_entry["force_vector"]]
        if write:
            rd.force_vector.set_state(vec)
        observed["force_vector"] = _same_vector(
            f"measurements.{name}.force_vector", vec, rd.force_vector.get_state()
        )

    return observed


_SURFACE_FIELDS = {
    "x_coordinate_m": "x-coordinate",
    "y_coordinate_m": "y-coordinate",
    "z_coordinate_m": "z-coordinate",
    "pressure_pa": "pressure",
    "total_pressure_pa": "total-pressure",
    "temperature_k": "temperature",
    "velocity_magnitude_m_s": "velocity-magnitude",
}
_SURFACE_REDUCTIONS = {
    "area_average": "surface-areaavg",
    "mass_weighted_average": "surface-massavg",
    "min": "surface-facetmin",
    "max": "surface-facetmax",
}


def _configure_surface(session, name, entry, write):
    zones = entry["zones"]
    key = "measurements." + name
    observed = {}
    if iso := entry.get("iso_surface"):
        surfaces = session.settings.results.surfaces.iso_surface
        target_name, = zones
        if target_name not in surfaces.get_object_names():
            if not write:
                raise ValueError(f"{key}: missing isosurface")
            surfaces.create(target_name)
        target = surfaces[target_name]
        observed["iso_field"] = setting_node(target.field, iso["phase"] + "-vof", write, key + ".iso_field")
        observed["iso_values"] = setting_node(target.iso_values, [iso["value"]], write, key + ".iso_values")
    if plane := entry.get("plane"):
        axis = plane["axis"]
        planes = session.settings.results.surfaces.plane_surface
        plane_name, = zones
        if plane_name not in planes.get_object_names():
            if not write:
                raise ValueError(f"{key}: missing measurement plane")
            planes.create(plane_name)
        target = planes[plane_name]
        method = {"x": "yz-plane", "y": "zx-plane", "z": "xy-plane"}[axis]
        observed["method"] = choice_node(target.method, method, write, key + ".plane.method")
        observed["position_m"] = setting_node(getattr(target, axis), plane["position_m"], write, key + ".plane.position")
    field = entry["field"]
    reduction = entry["reduction"]
    if field == "mass_flow_kg_s" and reduction == "integral":
        report_type = "surface-massflowrate"
    elif field == "volume_flow_m3_s" and reduction == "integral":
        report_type = "surface-volumeflowrate"
    elif field in _SURFACE_FIELDS and reduction in _SURFACE_REDUCTIONS:
        report_type = _SURFACE_REDUCTIONS[reduction]
    else:
        raise ValueError(f"{key}: unsupported surface measurement {field}/{reduction}")
    group = session.settings.solution.report_definitions.surface
    if name not in group.get_object_names():
        if not write:
            raise ValueError(f"{key}: missing surface report")
        group.create(name)
    report = group[name]
    observed["report_type"] = choice_node(report.report_type, report_type, write, key + ".report_type")
    if field in _SURFACE_FIELDS:
        observed["field"] = setting_node(report.field, _SURFACE_FIELDS[field], write, key + ".field")
    if write:
        report.surface_names.set_state(zones)
    observed["zones"] = sorted(report.surface_names.get_state())
    same_value(key + ".zones", sorted(zones), observed["zones"])
    return observed


def configure_measurements(
    session: Any,
    measurements: dict[str, dict[str, Any]] | None,
    *,
    reference_values: dict[str, Any] | None = None,
    write: bool,
) -> dict[str, Any]:
    """Configure reference values and persistent measurement reports."""
    snapshot: dict[str, Any] = {}
    if reference_values:
        snapshot["reference_values"] = apply_reference_values(session, reference_values, write=write)
    if measurements:
        configured: dict[str, Any] = {}
        for name in sorted(measurements):
            entry = measurements[name]
            if entry.get("kind") == "force":
                configured[name] = configure_force_measurement(session, name, entry, write=write)
            elif entry.get("kind") == "surface":
                snapshot.setdefault("surface_reports", {})[name] = _configure_surface(session, name, entry, write)
        if configured:
            snapshot["force_reports"] = configured
    return snapshot


def _extract_scalar(raw: Any, name: str) -> float:
    """Strictly extract a finite scalar from PyFluent report_definitions.compute() output.

    Fluent 24.2 SP0 returns `[value, 0]` (2-element list with trailing status/index 0)
    for force/drag/lift/moment report definitions, and `[value]` for surface reports.
    """
    val = raw
    if isinstance(val, dict):
        if name in val:
            val = val[name]
        elif len(val) == 1:
            val = next(iter(val.values()))
    if isinstance(val, (list, tuple)):
        if len(val) == 1:
            val = val[0]
        elif len(val) == 2 and isinstance(val[0], (int, float)) and not isinstance(val[0], bool) and val[1] in (0, "", None):
            val = val[0]
    if isinstance(val, dict) and len(val) == 1:
        val = next(iter(val.values()))
    if isinstance(val, (list, tuple)) and len(val) == 1:
        val = val[0]
    if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(float(val)):
        raise ValueError(f"measurement_non_finite:{name}:{raw!r}")
    return float(val)


def evaluate_force_measurements(
    session: Any,
    measurements: dict[str, dict[str, Any]] | None,
) -> dict[str, float]:
    """Evaluate configured force/coefficient report definitions via Fluent compute()."""
    if not measurements:
        return {}
    names = [name for name in sorted(measurements) if measurements[name].get("kind") == "force"]
    return compute_reports(session, names)


def evaluate_measurements(session, measurements):
    results = evaluate_force_measurements(session, measurements)
    names = [name for name, entry in sorted(measurements.items()) if entry["kind"] == "surface"]
    results.update(compute_reports(session, names))
    return results


def compute_reports(session, names):
    if not names:
        return {}
    raw = session.settings.solution.report_definitions.compute(report_defs=names)
    merged: dict[str, Any] = {}
    if isinstance(raw, dict):
        merged.update(raw)
    elif isinstance(raw, (list, tuple)):
        for row in raw:
            if isinstance(row, dict):
                merged.update(row)
    else:
        raise ValueError(f"unexpected_report_compute_payload:{type(raw).__name__}")
    results: dict[str, float] = {}
    for name in names:
        if name not in merged:
            raise ValueError(f"missing_measurement_result:{name}")
        results[name] = _extract_scalar(merged[name], name)
    return results

"""Offline physical bounds and spatial diagnostics for sampled scalar fields."""
from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
import math
from typing import Any

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

_TEMPERATURES = {"temperature_k", "static_temperature_k", "total_temperature_k"}
_POSITIVE = {
    **dict.fromkeys(_TEMPERATURES, "non_positive_absolute_temperature"),
    "absolute_pressure_pa": "non_positive_absolute_pressure",
    "density_kg_m3": "non_positive_density",
    "turbulent_dissipation_rate": "non_positive_dissipation_rate",
    "epsilon": "non_positive_dissipation_rate",
    "specific_dissipation_rate": "non_positive_specific_dissipation_rate",
    "omega": "non_positive_specific_dissipation_rate",
}
_NONNEGATIVE = {
    "turbulent_kinetic_energy": "negative_turbulent_kinetic_energy",
    "k": "negative_turbulent_kinetic_energy",
    "turbulent_viscosity_ratio": "negative_turbulent_viscosity_ratio",
}


def _number(value, *, finite=True):
    if type(value) not in (int, float):
        raise ValueError("expected_number")
    try:
        value = float(value)
    except OverflowError as exc:
        raise ValueError("number_out_of_range") from exc
    if finite and not math.isfinite(value):
        raise ValueError("expected_finite_number")
    return value


def _sequence(values):
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise ValueError("expected_array")
    return values


def _bounds(rule):
    if not isinstance(rule, dict) or rule.keys() - {"min", "max", "strictly_positive"}:
        raise ValueError("invalid_field_bounds")
    positive = rule.get("strictly_positive", False)
    if type(positive) is not bool:
        raise ValueError("invalid_strictly_positive")
    low = _number(rule["min"]) if "min" in rule else -math.inf
    high = _number(rule["max"]) if "max" in rule else math.inf
    if low > high or (positive and high <= 0):
        raise ValueError("inconsistent_field_bounds")
    return low, high, positive


def _checkerboard(values):
    low, high = min(values), max(values)
    if high - low <= 1e-12:
        return dict(sign_flip_fraction=0.0, roughness_ratio=0.0)
    # Normalize before differencing to avoid overflow in both differences and RMS.
    scale = max(abs(low), abs(high))
    width = high / scale - low / scale
    delta = [(b / scale - a / scale) / width for a, b in pairwise(values)]
    signs = [d > 0 for d in delta if d]
    flips = sum(a != b for a, b in pairwise(signs)) / max(1, len(signs) - 1)
    roughness = math.sqrt(math.fsum((b - a)**2 for a, b in pairwise(delta)) / (len(delta) - 1))
    return dict(sign_flip_fraction=flips, roughness_ratio=roughness)


def _backflow(velocity, areas):
    try:
        reverse_area = math.fsum(a for u, a in zip(velocity, areas) if u < 0)
        fraction = reverse_area / math.fsum(areas)
        forward = math.fsum(u * a for u, a in zip(velocity, areas) if u > 0)
        reverse = math.fsum(-u * a for u, a in zip(velocity, areas) if u < 0)
        ratio = reverse / forward if forward else None
    except OverflowError as exc:
        raise ValueError("flux_out_of_range") from exc
    if not all(math.isfinite(x) for x in (forward, reverse, ratio) if x is not None):
        raise ValueError("flux_out_of_range")
    return dict(backflow_fraction=fraction, backflow_flux_ratio=ratio)


def audit_field_physicality(
    *,
    fields: dict[str, Sequence[float]] | None = None,
    field_bounds: dict[str, dict[str, Any]] | None = None,
    boundary_temperature_range_k: Sequence[float] | None = None,
    has_heat_source: bool = False,
    species_mass_fractions: Sequence[Sequence[float]] | None = None,
    outlet_normal_velocity: Sequence[float] | None = None,
    outlet_face_areas: Sequence[float] | None = None,
    profile_values: Sequence[float] | None = None,
    max_backflow_fraction: float = 0.05,
    fraction_tolerance: float = 1e-3,
    temperature_overshoot_tol_k: float = 0.5,
    max_checkerboard_roughness: float = 0.25,
    min_checkerboard_sign_flips: float = 0.70,
) -> dict[str, Any]:
    """Count evaluated physical criteria. Empty or unrecognized data supply no evidence."""
    if (type(has_heat_source) is not bool or not 0 <= _number(max_backflow_fraction) <= 1
            or not 0 <= _number(min_checkerboard_sign_flips) <= 1
            or _number(fraction_tolerance) < 0 or _number(temperature_overshoot_tol_k) < 0
            or _number(max_checkerboard_roughness) < 0):
        raise ValueError("invalid_physicality_options")
    for mapping in (fields, field_bounds):
        if mapping is not None and (not isinstance(mapping, dict)
                                    or any(not isinstance(k, str) or not k.strip() for k in mapping)):
            raise ValueError("invalid_field_mapping")
    for rule in (field_bounds or {}).values():
        _bounds(rule)

    checks = dict(fields={}, species={}, backflow={}, checkerboard={})
    violations, warnings = [], []
    count = 0

    def check(failed, code, field, measured, limit, message):
        nonlocal count
        count += 1
        if failed:
            violations.append(dict(code=code, field=field, severity="fail", measured=measured,
                                   limit=limit, message=message))

    def samples(name, raw):
        values = [_number(v, finite=False) for v in _sequence(raw)]
        bad = sum(not math.isfinite(v) for v in values)
        if bad:
            check(True, "non_finite_values", name, bad, 0, "Samples must be finite.")
            return None
        return values

    temperatures = None
    if boundary_temperature_range_k is not None:
        temperatures = samples("boundary_temperature_range_k", boundary_temperature_range_k)
        if temperatures is not None and (len(temperatures) != 2 or not 0 < temperatures[0] <= temperatures[1]):
            raise ValueError("invalid_temperature_range")
    fraction_limits = [-fraction_tolerance, 1 + fraction_tolerance]
    for name, raw in (fields or {}).items():
        values = samples(name, raw)
        if not values:
            continue
        key = name.lower()
        low, high = min(values), max(values)
        measured = dict(min=low, max=high)
        before = count
        if key in _POSITIVE:
            check(low <= 0, _POSITIVE[key], name, low, 0, "Minimum must be strictly positive.")
        elif key in _NONNEGATIVE:
            check(low < 0, _NONNEGATIVE[key], name, low, 0, "Minimum must be nonnegative.")
        elif key == "volume_fraction":
            check(low < fraction_limits[0] or high > fraction_limits[1], "volume_fraction_bounds",
                  name, measured, fraction_limits, "Volume fraction outside tolerance.")
        if key in _TEMPERATURES and temperatures and not has_heat_source:
            t_min, t_max = temperatures
            tol = max(temperature_overshoot_tol_k, 1e-3 * (t_max - t_min))
            limits = [t_min - tol, _number(t_max + tol)]
            check(low < limits[0] or high > limits[1], "temperature_extrema_violation",
                  name, measured, limits, "Temperature outside source-free boundary extrema.")
        rule = (field_bounds or {}).get(name)
        if rule and (rule.keys() & {"min", "max"} or rule.get("strictly_positive")):
            lower, upper, positive = _bounds(rule)
            check(low < lower or high > upper or (positive and low <= 0), "field_bounds_violation",
                  name, measured, rule, "Field outside explicit bounds.")
        if count > before:
            checks["fields"][name] = dict(measured, count=len(values), checked_count=count - before)

    if species_mass_fractions is not None:
        rows = _sequence(species_mass_fractions)
        if not rows or any(not _sequence(row) or len(row) != len(rows[0]) for row in rows):
            raise ValueError("invalid_species_shape")
        species = [samples(f"species_mass_fractions[{i}]", row) for i, row in enumerate(rows)]
        if all(species):
            low, high = min(map(min, species)), max(map(max, species))
            try:
                error = max(abs(math.fsum(point) - 1) for point in zip(*species))
            except OverflowError as exc:
                raise ValueError("species_sum_out_of_range") from exc
            checks["species"] = dict(min=low, max=high, max_sum_error=error)
            check(low < fraction_limits[0] or high > fraction_limits[1], "species_fraction_bounds",
                  "species_mass_fractions", [low, high], fraction_limits, "Mass fraction outside tolerance.")
            check(error > fraction_tolerance, "species_sum_violation", "species_mass_fractions",
                  error, fraction_tolerance, "Mass fractions must sum to one at each point.")

    if outlet_face_areas is not None and outlet_normal_velocity is None:
        raise ValueError("missing_outlet_velocity")
    if outlet_normal_velocity is not None:
        velocity = samples("outlet_normal_velocity", outlet_normal_velocity)
        areas = ([1.0] * len(outlet_normal_velocity) if outlet_face_areas is None
                 else samples("outlet_face_areas", outlet_face_areas))
        if areas is not None and (len(areas) != len(outlet_normal_velocity) or any(a <= 0 for a in areas)):
            raise ValueError("invalid_outlet_areas")
        if velocity and areas:
            checks["backflow"] = metrics = _backflow(velocity, areas)
            fraction = metrics["backflow_fraction"]
            check(fraction > max_backflow_fraction, "outlet_backflow_exceeded", "outlet_normal_velocity",
                  fraction, max_backflow_fraction, "Backflow exceeds the permitted outlet fraction.")
            if 0 < fraction <= max_backflow_fraction:
                warnings.append(dict(code="minor_outlet_backflow", field="outlet_normal_velocity",
                                     severity="warning", measured=fraction, limit=max_backflow_fraction,
                                     message="Local outlet backflow within tolerance."))

    if profile_values is not None:
        profile = samples("profile_values", profile_values)
        if profile and len(profile) >= 5:
            checks["checkerboard"] = metrics = _checkerboard(profile)
            check(metrics["roughness_ratio"] > 0 and metrics["sign_flip_fraction"] >= min_checkerboard_sign_flips
                  and metrics["roughness_ratio"] >= max_checkerboard_roughness,
                  "checkerboard_oscillation", "profile_values", metrics,
                  dict(sign_flip_fraction=min_checkerboard_sign_flips, roughness_ratio=max_checkerboard_roughness),
                  "Profile alternates rapidly with large second differences.")

    result = dict(checked_count=count, checks=checks, violations=violations, warnings=warnings)
    if not count:
        return dict(result, verdict=Verdict.UNKNOWN.value, reason="no_evaluable_field_inputs")
    return dict(result, verdict=(Verdict.FAIL if violations else MECHANICAL_MAX_VERDICT).value)

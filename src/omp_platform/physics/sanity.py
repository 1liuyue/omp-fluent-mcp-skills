"""Advisory SI estimates for steady internal flow and model applicability."""
from __future__ import annotations

import math
from typing import Any


def _finite(value):
    if isinstance(value, dict):
        for item in value.values():
            _finite(item)
    elif isinstance(value, list):
        for item in value:
            _finite(item)
    elif isinstance(value, (int, float)) and not math.isfinite(value):
        raise ArithmeticError("Non-finite physical estimate")
    return value


def _positive(name, value, *, minimum_zero=False):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    if value < 0 or (not minimum_zero and value == 0):
        raise ValueError(f"{name} outside physical range")
    return float(value)


def _haaland(re, relative_roughness):
    argument = _finite((relative_roughness / 3.7) ** 1.11 + 6.9 / re)
    return 1 / (-1.8 * math.log10(argument)) ** 2


def _pressure(re, relative_roughness, head):
    factors = {}
    if re < 4000:
        factors["laminar"] = 64 / re
    if re >= 2300:
        factors["turbulent"] = _haaland(re, relative_roughness)
    regime = "transitional" if len(factors) == 2 else next(iter(factors))
    nominal = sum(factors.values()) / len(factors)
    return dict(regime=regime, friction_factor=nominal, friction_factors=factors,
                low_pa=0.5 * min(factors.values()) * head, nominal_pa=nominal * head,
                high_pa=5 * max(factors.values()) * head)


def _convection(re, pr, relative_roughness, k_over_d):
    low, nominal, high = 3.66, 4.0, 4.36
    result = dict(regime="laminar", correlation="fully_developed")
    if re >= 2300:
        if 0.5 <= pr <= 2000:
            f8 = _haaland(re, relative_roughness) / 8
            nu = f8 * (re - 1000) * pr / (1 + 12.7 * math.sqrt(f8) * (pr ** (2/3) - 1))
            result.update(correlation="Gnielinski")
        else:
            nu = 0.023 * re ** 0.8 * pr ** 0.4
            result.update(correlation="Dittus-Boelter",
                          correlation_applicability_warning="Pr outside Gnielinski range. Extrapolation only.")
        if re < 3000:
            result.update(regime="transitional")
            low, nominal, high = min(low, nu), (nominal + nu) / 2, max(high, nu)
        else:
            result.update(regime="turbulent")
            low = nominal = high = nu
    result.update(nusselt_low=low, nusselt_nominal=nominal, nusselt_high=high,
                  low_w_m2_k=0.4 * low * k_over_d, nominal_w_m2_k=nominal * k_over_d,
                  high_w_m2_k=3 * high * k_over_d)
    return result


def _warnings(re, mach, dims, roughness, diameter):
    rows = []

    def warn(code, metric, value, threshold, message, severity="warning"):
        rows.append(dict(code=code, severity=severity, metric=metric, value=value,
                         threshold=threshold, message=message))

    if mach >= 0.3:
        warn("compressible_flow", "mach", mach, 0.3, "Check compressibility and density model.")
    if "boussinesq_ratio" in dims and dims["boussinesq_ratio"] > 0.10:
        warn("boussinesq_invalid", "boussinesq_ratio", dims["boussinesq_ratio"], 0.10,
             "Density change exceeds the small-variation assumption.", "critical")
    if "brinkman" in dims and dims["brinkman"] >= 0.1:
        warn("viscous_heating_significant", "brinkman", dims["brinkman"], 0.1,
             "Include viscous dissipation in the energy assessment.")
    cfl = dims.get("advective_cfl")
    if cfl is not None and cfl > 1:
        warn("explicit_cfl_exceeded", "advective_cfl", cfl, 1, "Check explicit scheme stability.")
        if cfl > 10:
            warn("high_advective_cfl", "advective_cfl", cfl, 10, "Check transient time resolution.")
    if 2300 <= re < 4000:
        warn("transitional_regime", "reynolds", re, [2300, 4000], "Check sensitivity to flow regime.")
    if roughness >= 0.5 * diameter:
        warn("roughness_exceeds_diameter", "roughness_m", roughness, 0.5 * diameter,
             "Check roughness units and hydraulic diameter. Friction estimates unreliable.", "critical")
    return rows


def _plausibility(models, dp, dt, htc):
    checks = []

    def compare(metric, observed, bands, unit):
        if observed is None:
            return
        row = dict(metric=metric, observed=observed, status="not_evaluable")
        if bands:
            low = _finite(sum(b["low_" + unit] for b in bands))
            high = _finite(sum(b["high_" + unit] for b in bands))
            row.update(low=low, high=high)
            if observed < 0 or observed < low / 10 or observed > _finite(high * 10):
                row.update(status="warning_order_of_magnitude")
            elif low <= observed <= high:
                row.update(status="plausible")
            else:
                row.update(status="borderline")
        checks.append(row)

    if dt is not None:
        expected = models.get("bulk_thermal_balance", {}).get("delta_t_bulk_k")
        row = dict(metric="observed_delta_t_k", observed=dt, expected=expected, status="not_evaluable")
        if expected is not None and abs(expected) > 1e-12:
            error = abs((dt - expected) / expected)
            row.update(relative_error=error, status="first_law_violation" if error > 0.25 else "plausible")
        checks.append(row)
    pressure_models = ("internal_pressure_drop", "porous_pressure_drop")
    compare("observed_delta_p_pa", dp, [models[key] for key in pressure_models if key in models], "pa")
    convection = models.get("internal_convection")
    compare("observed_htc_w_m2_k", htc, [convection] if convection else [], "w_m2_k")
    if not checks:
        return None
    order = ("not_evaluable", "plausible", "borderline", "warning_order_of_magnitude", "first_law_violation")
    return dict(overall_status=max((row["status"] for row in checks), key=order.index), checks=checks)


def evaluate_physics_sanity(
    scales: dict[str, Any], *, velocity_m_s: float, length_m: float, density_kg_m3: float,
    viscosity_pa_s: float, speed_of_sound_m_s: float = 343.0, area_m2: float | None = None,
    delta_density_kg_m3: float | None = None, gravity_m_s2: float = 9.81,
    specific_heat_j_kg_k: float | None = None, thermal_conductivity_w_m_k: float | None = None,
    flow_length_m: float | None = None, roughness_m: float = 0.0, heat_load_w: float | None = None,
    delta_temperature_k: float | None = None, time_step_s: float | None = None,
    cell_size_m: float | None = None, viscous_resistance_1_m2: float | None = None,
    inertial_resistance_1_m: float | None = None, observed_delta_p_pa: float | None = None,
    observed_delta_t_k: float | None = None, observed_htc_w_m2_k: float | None = None,
) -> dict[str, Any]:
    """Use matching operating_scales. The characteristic length is the hydraulic diameter."""
    _finite(scales)
    u = _positive("velocity_m_s", velocity_m_s)
    diameter = _positive("length_m", length_m)
    rho = _positive("density_kg_m3", density_kg_m3)
    mu = _positive("viscosity_pa_s", viscosity_pa_s)
    sound = _positive("speed_of_sound_m_s", speed_of_sound_m_s)
    _positive("gravity_m_s2", gravity_m_s2)
    roughness = _positive("roughness_m", roughness_m, minimum_zero=True)
    for name, value in dict(area_m2=area_m2, specific_heat_j_kg_k=specific_heat_j_kg_k,
                            thermal_conductivity_w_m_k=thermal_conductivity_w_m_k,
                            flow_length_m=flow_length_m, time_step_s=time_step_s, cell_size_m=cell_size_m).items():
        if value is not None:
            _positive(name, value)
    for name, value in dict(viscous_resistance_1_m2=viscous_resistance_1_m2,
                            inertial_resistance_1_m=inertial_resistance_1_m,
                            observed_htc_w_m2_k=observed_htc_w_m2_k).items():
        if value is not None:
            _positive(name, value, minimum_zero=True)
    for value in (delta_density_kg_m3, heat_load_w, delta_temperature_k, observed_delta_p_pa, observed_delta_t_k):
        if value is not None and (type(value) not in (int, float) or not math.isfinite(value)):
            raise ValueError("Expected finite signed quantity")

    re = _positive("reynolds", scales["reynolds"])
    mach = _positive("mach", scales["mach"], minimum_zero=True)
    pr = scales.get("prandtl")
    cp, k = specific_heat_j_kg_k, thermal_conductivity_w_m_k
    dims, models = {}, {}
    if pr is not None:
        pr = _positive("prandtl", pr)
        dims["peclet"] = re * pr
    if "richardson" in scales:
        ri = _positive("richardson", scales["richardson"], minimum_zero=True)
        dims["grashof"] = ri * re * re
        if pr is not None:
            dims["rayleigh"] = dims["grashof"] * pr
    if delta_density_kg_m3 is not None:
        dims["boussinesq_ratio"] = abs(delta_density_kg_m3) / rho
    if time_step_s is not None and cell_size_m is not None:
        dims.update(advective_cfl=u * time_step_s / cell_size_m,
                    acoustic_cfl=(u + sound) * time_step_s / cell_size_m)
    if cp is not None and k is not None:
        if pr is None:
            pr = _finite(mu * cp / k)
        if delta_temperature_k:
            dims["eckert"] = u ** 2 / _finite(float(cp) * abs(delta_temperature_k))
            dims["brinkman"] = pr * dims["eckert"]
        models["internal_convection"] = _convection(re, pr, _finite(roughness / diameter), k / diameter)
    if flow_length_m is not None:
        dims["residence_time_s"] = flow_length_m / u
        dynamic = 0.5 * rho * u * u
        models["internal_pressure_drop"] = _pressure(re, _finite(roughness / diameter), flow_length_m / diameter * dynamic)
        if viscous_resistance_1_m2 is not None or inertial_resistance_1_m is not None:
            visc = mu * (viscous_resistance_1_m2 or 0) * u * flow_length_m
            inert = dynamic * (inertial_resistance_1_m or 0) * flow_length_m
            total = visc + inert
            models["porous_pressure_drop"] = dict(
                viscous_pa=visc, inertial_pa=inert, viscous_fraction=visc / total if total else None,
                low_pa=0.3 * total, nominal_pa=total, high_pa=3 * total)
    if heat_load_w is not None and area_m2 is not None and cp is not None:
        capacity = _finite(rho * area_m2 * u * cp)
        models["bulk_thermal_balance"] = dict(delta_t_bulk_k=heat_load_w / capacity, first_law_exact=True)
    envelope = dict(advisory_only=True, evidence_role="order_of_magnitude_sanity_only",
                    dimensionless=dims, correlations=models)
    return _finite(dict(envelope=envelope, warnings=_warnings(re, mach, dims, roughness, diameter),
                        plausibility=_plausibility(models, observed_delta_p_pa, observed_delta_t_k, observed_htc_w_m2_k)))

"""Core CFD scaling, wall y+ audit, strict GCI, and field-validation kernels."""
from __future__ import annotations

import math
from typing import Any, Iterable

import numpy as np

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def _require_positive_finite(name: str, value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite positive number")
    fval = float(value)
    if not math.isfinite(fval) or fval <= 0.0:
        raise ValueError(f"{name} must be finite and > 0, got {value!r}")
    return fval


def operating_scales(
    velocity_m_s: float,
    length_m: float,
    density_kg_m3: float,
    viscosity_pa_s: float,
    *,
    speed_of_sound_m_s: float = 343.0,
    area_m2: float | None = None,
    target_yplus: float = 1.0,
    turbulence_intensity: float = 0.05,
    length_scale_ratio: float = 0.07,
    delta_density_kg_m3: float | None = None,
    gravity_m_s2: float = 9.81,
    specific_heat_j_kg_k: float | None = None,
    thermal_conductivity_w_m_k: float | None = None,
) -> dict[str, Any]:
    """Compute dimensionless numbers, boundary-layer scales, and inlet turbulence estimates."""
    u = _require_positive_finite("velocity_m_s", velocity_m_s)
    l_char = _require_positive_finite("length_m", length_m)
    rho = _require_positive_finite("density_kg_m3", density_kg_m3)
    mu = _require_positive_finite("viscosity_pa_s", viscosity_pa_s)
    c_sound = _require_positive_finite("speed_of_sound_m_s", speed_of_sound_m_s)
    yplus_tgt = _require_positive_finite("target_yplus", target_yplus)
    ti = _require_positive_finite("turbulence_intensity", turbulence_intensity)
    ls_ratio = _require_positive_finite("length_scale_ratio", length_scale_ratio)

    reynolds = rho * u * l_char / mu
    mach = u / c_sound
    dynamic_pressure = 0.5 * rho * u * u

    mass_flow: float | None = None
    if area_m2 is not None:
        area = _require_positive_finite("area_m2", area_m2)
        mass_flow = rho * area * u

    # Optional buoyancy Richardson number (Ri = g * |delta_rho| * L / (rho * u^2))
    richardson: float | None = None
    buoyancy_significant: bool | None = None
    buoyancy_regime: str | None = None
    if delta_density_kg_m3 is not None:
        if isinstance(delta_density_kg_m3, bool) or not isinstance(delta_density_kg_m3, (int, float)) or not math.isfinite(float(delta_density_kg_m3)):
            raise ValueError(f"delta_density_kg_m3 must be a finite number, got {delta_density_kg_m3!r}")
        g_val = _require_positive_finite("gravity_m_s2", gravity_m_s2)
        richardson = g_val * abs(float(delta_density_kg_m3)) * l_char / (rho * u * u)
        buoyancy_significant = richardson >= 0.05
        if richardson < 0.05:
            buoyancy_regime = "forced_convection"
        elif richardson <= 10.0:
            buoyancy_regime = "mixed_convection"
        else:
            buoyancy_regime = "buoyancy_dominated"

    # Optional Prandtl number (Pr = mu * cp / k)
    prandtl: float | None = None
    if specific_heat_j_kg_k is not None and thermal_conductivity_w_m_k is not None:
        cp_val = _require_positive_finite("specific_heat_j_kg_k", specific_heat_j_kg_k)
        k_val = _require_positive_finite("thermal_conductivity_w_m_k", thermal_conductivity_w_m_k)
        prandtl = mu * cp_val / k_val

    # Flow regime classification (pipe/duct nominal thresholds)
    if reynolds < 2300.0:
        flow_regime = "laminar"
    elif reynolds < 4000.0:
        flow_regime = "transitional"
    else:
        flow_regime = "turbulent"
    turbulent_correlation_warning = reynolds < 2300.0

    # Schlichting turbulent flat-plate estimate for initial boundary-layer sizing
    cf = 0.058 * (reynolds ** -0.2)
    tau_w = 0.5 * cf * rho * u * u
    u_tau = math.sqrt(tau_w / rho)
    first_layer_center_m = yplus_tgt * mu / (rho * u_tau)
    first_layer_height_m = 2.0 * first_layer_center_m

    # Standard isotropic inlet turbulence estimates
    k_inlet = 1.5 * (u * ti) ** 2
    l_turb = ls_ratio * l_char
    c_mu = 0.09
    epsilon_inlet = (c_mu ** 0.75) * (k_inlet ** 1.5) / l_turb
    omega_inlet = math.sqrt(k_inlet) / ((c_mu ** 0.25) * l_turb)

    out: dict[str, Any] = {
        "reynolds": reynolds,
        "flow_regime": flow_regime,
        "turbulent_correlation_warning": turbulent_correlation_warning,
        "mach": mach,
        "compressible_warning": mach >= 0.3,
        "dynamic_pressure_pa": dynamic_pressure,
        "mass_flow_kg_s": mass_flow,
        "skin_friction_cf_est": cf,
        "friction_velocity_m_s": u_tau,
        "first_layer_height_m": first_layer_height_m,
        "target_yplus": yplus_tgt,
        "inlet_k_m2_s2": k_inlet,
        "inlet_epsilon_m2_s3": epsilon_inlet,
        "inlet_omega_1_s": omega_inlet,
    }
    if richardson is not None:
        out["richardson"] = richardson
        out["buoyancy_significant"] = buoyancy_significant
        out["buoyancy_regime"] = buoyancy_regime
    if prandtl is not None:
        out["prandtl"] = prandtl
    return out


def audit_yplus(
    yplus_values: Any,
    *,
    wall_treatment: str = "low_re",
) -> dict[str, Any]:
    """Audit wall y+ distribution across mutually exclusive boundary-layer bands."""
    if wall_treatment not in {"low_re", "wall_function", "yplus_insensitive"}:
        raise ValueError(f"Unsupported wall_treatment: {wall_treatment!r}")

    arr = np.asarray(yplus_values, dtype=np.float64).reshape(-1)
    total = int(arr.size)
    finite_mask = np.isfinite(arr)
    valid = arr[finite_mask]
    non_finite_count = total - int(valid.size)

    if valid.size == 0:
        return {
            "verdict": Verdict.UNKNOWN.value,
            "wall_treatment": wall_treatment,
            "total_count": total,
            "finite_count": 0,
            "non_finite_count": non_finite_count,
            "bands": {},
            "summary": None,
        }

    negative_count = int((valid < 0.0).sum())
    if negative_count > 0:
        return {
            "verdict": Verdict.FAIL.value,
            "wall_treatment": wall_treatment,
            "reason": "negative_yplus_detected",
            "negative_count": negative_count,
            "total_count": total,
            "finite_count": int(valid.size),
            "non_finite_count": non_finite_count,
            "bands": {},
            "summary": None,
        }

    n = float(valid.size)
    # Mutually exclusive bands summing to 1.0
    resolved = int((valid <= 1.0).sum())
    viscous_sublayer = int(((valid > 1.0) & (valid <= 5.0)).sum())
    buffer_layer = int(((valid > 5.0) & (valid < 30.0)).sum())
    log_law = int(((valid >= 30.0) & (valid <= 300.0)).sum())
    too_coarse = int((valid > 300.0).sum())

    bands = {
        "resolved_le_1": {"count": resolved, "fraction": resolved / n},
        "viscous_sublayer_1_to_5": {"count": viscous_sublayer, "fraction": viscous_sublayer / n},
        "buffer_5_to_30": {"count": buffer_layer, "fraction": buffer_layer / n},
        "log_law_30_to_300": {"count": log_law, "fraction": log_law / n},
        "too_coarse_gt_300": {"count": too_coarse, "fraction": too_coarse / n},
    }

    p50 = float(np.percentile(valid, 50))
    p95 = float(np.percentile(valid, 95))
    summary = {
        "min": float(valid.min()),
        "median": p50,
        "p95": p95,
        "max": float(valid.max()),
        "mean": float(valid.mean()),
    }

    if non_finite_count > 0:
        verdict = Verdict.FAIL
    elif wall_treatment == "low_re":
        verdict = MECHANICAL_MAX_VERDICT if (p50 <= 1.0 and p95 <= 5.0) else Verdict.FAIL
    elif wall_treatment == "wall_function":
        verdict = (
            MECHANICAL_MAX_VERDICT
            if (bands["buffer_5_to_30"]["fraction"] <= 0.15 and bands["too_coarse_gt_300"]["fraction"] <= 0.05)
            else Verdict.FAIL
        )
    else:  # yplus_insensitive
        verdict = (
            MECHANICAL_MAX_VERDICT
            if (bands["buffer_5_to_30"]["fraction"] <= 0.25 and bands["too_coarse_gt_300"]["fraction"] <= 0.05)
            else Verdict.FAIL
        )

    return {
        "verdict": verdict.value,
        "wall_treatment": wall_treatment,
        "total_count": total,
        "finite_count": int(valid.size),
        "non_finite_count": non_finite_count,
        "bands": bands,
        "summary": summary,
    }


def compute_gci(
    phi_coarse: float,
    phi_medium: float,
    phi_fine: float,
    r21: float,
    r32: float,
    *,
    fs: float = 1.25,
) -> dict[str, Any]:
    """Compute Celik/Roache Grid Convergence Index with strict 1 <= p <= 2 validity enforcement.

    When convergence is oscillatory, divergent, or apparent order p is outside [1, 2],
    degrades honestly to `sensitivity_only` with Verdict.UNKNOWN.
    """
    for name, val in [
        ("phi_coarse", phi_coarse),
        ("phi_medium", phi_medium),
        ("phi_fine", phi_fine),
        ("r21", r21),
        ("r32", r32),
        ("fs", fs),
    ]:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            return {
                "mode": "sensitivity_only",
                "verdict": Verdict.UNKNOWN.value,
                "reason": f"non_finite_input:{name}",
            }

    if fs <= 0:
        return dict(mode='sensitivity_only', verdict=Verdict.UNKNOWN.value, reason='invalid_safety_factor')
    if r21 <= 1.0 or r32 <= 1.0:
        return {
            "mode": "sensitivity_only",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "refinement_ratio_must_exceed_1",
        }

    e21 = float(phi_fine) - float(phi_medium)
    e32 = float(phi_medium) - float(phi_coarse)

    if e32 == 0.0:
        return {
            "mode": "sensitivity_only",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "zero_coarse_medium_difference",
            "e21": e21,
            "e32": e32,
        }

    if e21 == 0.0:
        return {
            "mode": "sensitivity_only",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "zero_medium_fine_difference",
            "e21": e21,
            "e32": e32,
        }

    conv_ratio = e21 / e32
    if conv_ratio < 0.0:
        return {
            "mode": "sensitivity_only",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "oscillatory_convergence",
            "convergence_ratio": conv_ratio,
            "e21": e21,
            "e32": e32,
        }
    if conv_ratio >= 1.0:
        return {
            "mode": "sensitivity_only",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "divergent_mesh_sequence",
            "convergence_ratio": conv_ratio,
            "e21": e21,
            "e32": e32,
        }

    # h1=fine. For unequal ratios the log difference ratio is monotone in p.
    # Taking abs() of a fixed-point iterate can manufacture a positive order.
    a, b = math.log(r21), math.log(r32)
    target = math.log(abs(e32)) - math.log(abs(e21))
    if not math.isfinite(target) or target <= math.log(b/a):
        return dict(mode='sensitivity_only', verdict=Verdict.UNKNOWN.value, reason='no_positive_apparent_order')
    if r21 == r32:
        p = target / a
    else:
        def residual(order):
            return (order*b + math.log(-math.expm1(-order*b))
                    - math.log(-math.expm1(-order*a)) - target)
        low, high = 0., 2.
        while residual(high)<0:
            high *= 2
        for _ in range(60):
            mid = (low+high)/2
            if residual(mid)<0:
                low = mid
            else:
                high = mid
        p = high
    for edge in (1., 2.):
        if math.isclose(p,edge,rel_tol=1e-12):
            p = edge
    if not (1.0 <= p <= 2.0):
        return {
            "mode": "sensitivity_only",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "apparent_order_outside_1_to_2",
            "apparent_order_p": p,
            "convergence_ratio": conv_ratio,
            "gci_fine_pct": None,
        }

    r21_p = r21 ** p
    r32_p = r32 ** p
    phi_ext_21 = (r21_p * phi_fine - phi_medium) / (r21_p - 1.0)
    denom_fine = abs(phi_fine) if abs(phi_fine) > 1e-15 else None
    denom_med = abs(phi_medium) if abs(phi_medium) > 1e-15 else None
    if denom_fine is None or denom_med is None:
        return {
            "mode": "sensitivity_only",
            "verdict": Verdict.UNKNOWN.value,
            "reason": "near_zero_phi_reference",
            "apparent_order_p": p,
            "phi_ext_21": phi_ext_21,
        }

    e_a21 = abs(e21) / denom_fine
    e_a32 = abs(e32) / denom_med
    gci_fine_pct = 100.0 * fs * e_a21 / (r21_p - 1.0)
    gci_medium_pct = 100.0 * fs * e_a32 / (r32_p - 1.0)
    asymptotic_ratio = gci_medium_pct / (r21_p * gci_fine_pct) if gci_fine_pct > 0 else None

    return {
        "mode": "gci_valid",
        "verdict": MECHANICAL_MAX_VERDICT.value,
        "apparent_order_p": p,
        "convergence_ratio": conv_ratio,
        "phi_ext_21": phi_ext_21,
        "gci_fine_pct": gci_fine_pct,
        "gci_medium_pct": gci_medium_pct,
        "asymptotic_ratio": asymptotic_ratio,
    }


def compare_field_coverage(
    planned_ids: Iterable[str],
    observed_records: Iterable[dict[str, Any]],
    *,
    rel_tol: float = 0.05,
    abs_tol: float = 1e-6,
    reference_scale: float | None = None,
) -> dict[str, Any]:
    """Compare simulated vs field measurements enforcing F1a-F1d integrity guards.

    Each observed record must contain: {"id": str, "simulated": float, "field": float}.
    """
    planned_list = list(planned_ids)
    seen_planned: set[str] = set()
    dup_planned: list[str] = []
    for pid in planned_list:
        if pid in seen_planned:
            dup_planned.append(pid)
        seen_planned.add(pid)

    obs_by_id: dict[str, dict[str, Any]] = {}
    dup_observed: list[str] = []
    for rec in observed_records:
        rid = str(rec.get("id", ""))
        if rid in obs_by_id:
            dup_observed.append(rid)
        else:
            obs_by_id[rid] = rec

    if dup_planned or dup_observed:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "duplicate_ids_detected",
            "duplicate_planned_ids": sorted(set(dup_planned)),
            "duplicate_observed_ids": sorted(set(dup_observed)),
            "items": [],
        }

    missing_ids = sorted(seen_planned - set(obs_by_id.keys()))
    if missing_ids:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "missing_planned_ids",
            "missing_ids": missing_ids,
            "items": [],
        }

    items: list[dict[str, Any]] = []
    any_fail = False
    any_unknown = False
    ref_scale = float(reference_scale) if reference_scale is not None else 0.0

    for pid in planned_list:
        rec = obs_by_id[pid]
        sim_val = rec.get("simulated")
        fld_val = rec.get("field")
        sim_ok = not isinstance(sim_val, bool) and isinstance(sim_val, (int, float)) and math.isfinite(float(sim_val))
        fld_ok = not isinstance(fld_val, bool) and isinstance(fld_val, (int, float)) and math.isfinite(float(fld_val))
        if not (sim_ok and fld_ok):
            any_unknown = True
            items.append(
                {
                    "id": pid,
                    "simulated": sim_val,
                    "field": fld_val,
                    "verdict": Verdict.UNKNOWN.value,
                    "reason": "non_finite_or_missing_value",
                }
            )
            continue

        s_f = float(sim_val)
        f_f = float(fld_val)
        abs_err = abs(s_f - f_f)
        denom = max(abs(f_f), ref_scale)
        rel_err = (abs_err / denom) if denom > 0.0 else None

        within_abs = abs_err <= abs_tol
        within_rel = (rel_err is not None) and (rel_err <= rel_tol)
        ok = within_abs or within_rel
        if not ok:
            any_fail = True
        items.append(
            {
                "id": pid,
                "simulated": s_f,
                "field": f_f,
                "abs_error": abs_err,
                "rel_error": rel_err,
                "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
            }
        )

    if any_fail:
        overall = Verdict.FAIL
    elif any_unknown:
        overall = Verdict.UNKNOWN
    elif items:
        overall = MECHANICAL_MAX_VERDICT
    else:
        overall = Verdict.NOT_APPLICABLE

    return {
        "verdict": overall.value,
        "planned_count": len(planned_list),
        "matched_count": len(items),
        "items": items,
    }


def evaluate_velocity_profile_validation(
    simulated: Any,
    observed: Any,
    *,
    denominator_mode: str = "range",
    max_nrmse: float = 0.10,
    max_mae: float | None = None,
) -> dict[str, Any]:
    """Evaluate 1D/profile CFD vs experimental validation using ASME V&V 20 amplitude metrics.

    Uses RMSE, MAE, max_abs_error, and NRMSE (with explicit denominator) as primary gates;
    Pearson r is reported strictly as an auxiliary shape indicator and never passes alone.
    """
    if denominator_mode not in {"range", "mean_abs", "rms"}:
        raise ValueError(f"Unsupported denominator_mode: {denominator_mode!r}")

    sim = np.asarray(simulated, dtype=np.float64).reshape(-1)
    obs = np.asarray(observed, dtype=np.float64).reshape(-1)
    if sim.size == 0 or obs.size == 0 or sim.size != obs.size:
        return {
            "verdict": Verdict.UNKNOWN.value,
            "reason": "empty_or_mismatched_lengths",
            "count": int(min(sim.size, obs.size)),
        }
    if not (np.all(np.isfinite(sim)) and np.all(np.isfinite(obs))):
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "non_finite_values",
            "count": int(sim.size),
        }

    diff = sim - obs
    rmse = float(np.sqrt(np.mean(diff * diff)))
    mae = float(np.mean(np.abs(diff)))
    max_abs = float(np.max(np.abs(diff)))
    mean_bias = float(np.mean(diff))

    if denominator_mode == "range":
        denom = float(np.max(obs) - np.min(obs))
    elif denominator_mode == "mean_abs":
        denom = float(np.mean(np.abs(obs)))
    else:
        denom = float(np.sqrt(np.mean(obs * obs)))

    nrmse: float | None = rmse / denom if denom > 1e-12 else None

    pearson_r: float | None = None
    if sim.size >= 2 and float(np.std(sim)) > 0.0 and float(np.std(obs)) > 0.0:
        pearson_r = float(np.corrcoef(sim, obs)[0, 1])

    failures: list[str] = []
    if nrmse is None:
        failures.append("near_zero_denominator")
    elif nrmse > float(max_nrmse):
        failures.append("nrmse_exceeds_tolerance")
    if max_mae is not None and mae > float(max_mae):
        failures.append("mae_exceeds_tolerance")

    verdict = Verdict.FAIL if failures else MECHANICAL_MAX_VERDICT
    return {
        "verdict": verdict.value,
        "count": int(sim.size),
        "rmse": rmse,
        "mae": mae,
        "max_abs_error": max_abs,
        "mean_bias": mean_bias,
        "denominator_mode": denominator_mode,
        "denominator_value": denom,
        "nrmse": nrmse,
        "pearson_r_auxiliary": pearson_r,
        "failures": failures,
    }


def classify_gci_sequence(phi_coarse: float, phi_medium: float, phi_fine: float) -> str:
    """Classify a coarse-to-fine 3-mesh sequence (monotone, oscillatory, divergent, indeterminate)."""
    dc = phi_medium - phi_coarse
    df = phi_fine - phi_medium
    if not dc or not df:
        return "indeterminate"
    ratio = df / dc
    if ratio <= -1.0:
        return "oscillatory_divergent"
    if ratio < 0.0:
        return "oscillatory"
    if ratio >= 1.0:
        return "divergent"
    return "monotone"


def evaluate_gci_iteration_pairs(
    values: Sequence[float],
    iteration_ranges: Sequence[float],
    max_iteration_fraction: float,
    *,
    index_key: str = "indices",
    allowed_key: str = "allowed",
) -> list[dict[str, Any]]:
    """Check whether iterative scatter is negligible compared to mesh-refinement delta."""
    pairs: list[dict[str, Any]] = []
    for i in range(len(values) - 1):
        allowed = max_iteration_fraction * abs(values[i + 1] - values[i])
        scatter = iteration_ranges[i] + iteration_ranges[i + 1]
        pairs.append({
            index_key: [i, i + 1],
            allowed_key: allowed,
            "scatter": scatter,
            "resolved": scatter <= allowed,
        })
    return pairs

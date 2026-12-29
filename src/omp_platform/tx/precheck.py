"""Physical conservation and Fluent 24.2 SP0 API pitfall pre-checks for CaseSpecIR."""
from __future__ import annotations

from typing import Any

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

from .ir_types import CaseSpecIR, is_finite_number, scan_non_finite


def evaluate_precheck(
    spec_ir: CaseSpecIR,
    patch: dict[str, Any],
    *,
    boundary_areas: dict[str, float] | None = None,
    strict_missing_areas: bool = False,
) -> dict[str, Any]:
    """Run physical conservation and Fluent 24.2 pitfall checks against CaseSpecIR."""
    if spec_ir.schema_version == 3:
        from .regional_setup import regional_precheck
        return regional_precheck(spec_ir.extras, patch, boundary_areas, declared_limits=spec_ir.limits)
    areas = boundary_areas or {}
    checks: list[dict[str, Any]] = []
    repairs: list[dict[str, Any]] = []

    # 1. Non-finite numeric guard across entire patch
    non_finite_fields = scan_non_finite(patch)
    if non_finite_fields:
        checks.append(
            {
                "check": "finite_patch_values",
                "verdict": Verdict.BLOCKED.value,
                "reason": "non_finite_values_in_patch",
                "fields": non_finite_fields,
            }
        )
        return {
            "overall_verdict": Verdict.BLOCKED.value,
            "checks": checks,
            "repairs": repairs,
        }

    # 2. Mass-flow dimensional consistency check (velocity_m_s and/or direct mass_flow_kg_s)
    target_mdot = spec_ir.raw_target_mass_flow
    inlet_name = patch.get("boundary") or spec_ir.operating_point.inlet_boundary
    velocity = patch.get("velocity_m_s")
    direct_mdot = patch.get("mass_flow_kg_s")
    rho = patch.get("density_kg_m3", spec_ir.raw_density)

    if velocity is not None and direct_mdot is not None:
        repair = {
            "field": "mass_flow_kg_s",
            "boundary": inlet_name,
            "reason": (
                "Cannot specify both 'velocity_m_s' and 'mass_flow_kg_s' in the same patch; "
                "choose one inlet boundary parameterization."
            ),
        }
        repairs.append(repair)
        checks.append(
            {
                "check": "inlet_bc_exclusivity",
                "verdict": Verdict.BLOCKED.value,
                "reason": "conflicting_velocity_and_mass_flow_in_patch",
                "boundary": inlet_name,
                "repair": repair,
            }
        )
        return {"overall_verdict": Verdict.BLOCKED.value, "checks": checks, "repairs": repairs}

    if target_mdot is not None and direct_mdot is not None:
        if not is_finite_number(target_mdot) or float(target_mdot) <= 0:
            checks.append(
                {
                    "check": "inlet_mass_flow_direct_consistency",
                    "verdict": Verdict.UNKNOWN.value,
                    "reason": "invalid_target_mass_flow",
                }
            )
        else:
            mdot_val = float(direct_mdot)
            target_val = float(target_mdot)
            rel_err = abs(mdot_val - target_val) / abs(target_val)
            rel_tol = spec_ir.tolerances.mass_flow_rel_tol
            if rel_err > rel_tol:
                repair = {
                    "field": "mass_flow_kg_s",
                    "boundary": inlet_name,
                    "current_value": mdot_val,
                    "suggested_value": round(target_val, 8),
                    "unit": "kg/s",
                    "reason": (
                        f"direct mass flow {mdot_val:.6g} kg/s differs from target "
                        f"{target_val:.6g} kg/s by {rel_err:.2%}"
                    ),
                }
                repairs.append(repair)
                checks.append(
                    {
                        "check": "inlet_mass_flow_direct_consistency",
                        "verdict": Verdict.BLOCKED.value,
                        "direct_mass_flow_kg_s": mdot_val,
                        "target_mass_flow_kg_s": target_val,
                        "relative_error": rel_err,
                        "relative_tolerance": rel_tol,
                        "repair": repair,
                    }
                )
            else:
                checks.append(
                    {
                        "check": "inlet_mass_flow_direct_consistency",
                        "verdict": MECHANICAL_MAX_VERDICT.value,
                        "direct_mass_flow_kg_s": mdot_val,
                        "target_mass_flow_kg_s": target_val,
                        "relative_error": rel_err,
                        "relative_tolerance": rel_tol,
                    }
                )

    if target_mdot is not None and velocity is not None:
        if spec_ir.regime.compressible and not spec_ir.regime.allow_incompressible_mass_check:
            checks.append(
                {
                    "check": "inlet_mass_flow_consistency",
                    "verdict": Verdict.NOT_APPLICABLE.value,
                    "reason": "compressible_regime_requires_state_dependent_density",
                }
            )
        elif not is_finite_number(target_mdot) or float(target_mdot) <= 0:
            checks.append(
                {
                    "check": "inlet_mass_flow_consistency",
                    "verdict": Verdict.UNKNOWN.value,
                    "reason": "invalid_target_mass_flow",
                }
            )
        elif inlet_name not in areas or not is_finite_number(areas.get(inlet_name)) or float(areas[inlet_name]) <= 0:
            verdict_val = Verdict.BLOCKED.value if strict_missing_areas else Verdict.UNKNOWN.value
            entry: dict[str, Any] = {
                "check": "inlet_mass_flow_consistency",
                "verdict": verdict_val,
                "reason": "missing_or_invalid_boundary_area",
                "boundary": inlet_name,
            }
            if strict_missing_areas:
                repair = {
                    "field": "boundary_areas",
                    "boundary": inlet_name,
                    "reason": (
                        "Frozen spec requires inlet mass-flow verification; provide positive boundary_areas "
                        "or register them in a mesh transaction before applying velocity_m_s."
                    ),
                }
                repairs.append(repair)
                entry["repair"] = repair
            checks.append(entry)
        elif not is_finite_number(rho) or float(rho) <= 0:
            checks.append(
                {
                    "check": "inlet_mass_flow_consistency",
                    "verdict": Verdict.UNKNOWN.value,
                    "reason": "missing_or_invalid_density",
                }
            )
        else:
            area_val = float(areas[inlet_name])
            rho_val = float(rho)
            vel_val = float(velocity)
            target_val = float(target_mdot)
            implied_mdot = rho_val * area_val * vel_val
            rel_err = abs(implied_mdot - target_val) / abs(target_val)
            rel_tol = spec_ir.tolerances.mass_flow_rel_tol
            if rel_err > rel_tol:
                suggested_v = target_val / (rho_val * area_val)
                repair = {
                    "field": "velocity_m_s",
                    "boundary": inlet_name,
                    "current_value": vel_val,
                    "suggested_value": round(suggested_v, 8),
                    "unit": "m/s",
                    "reason": (
                        f"implied mass flow {implied_mdot:.6g} kg/s differs from target "
                        f"{target_val:.6g} kg/s by {rel_err:.2%}"
                    ),
                }
                repairs.append(repair)
                checks.append(
                    {
                        "check": "inlet_mass_flow_consistency",
                        "verdict": Verdict.BLOCKED.value,
                        "implied_mass_flow_kg_s": implied_mdot,
                        "target_mass_flow_kg_s": target_val,
                        "relative_error": rel_err,
                        "relative_tolerance": rel_tol,
                        "repair": repair,
                    }
                )
            else:
                checks.append(
                    {
                        "check": "inlet_mass_flow_consistency",
                        "verdict": MECHANICAL_MAX_VERDICT.value,
                        "implied_mass_flow_kg_s": implied_mdot,
                        "target_mass_flow_kg_s": target_val,
                        "relative_error": rel_err,
                        "relative_tolerance": rel_tol,
                    }
                )

    # 3. Thermal heat-load consistency check
    target_q = spec_ir.raw_target_heat_load
    heat_flux = patch.get("heat_flux_w_m2")
    thermal_boundary = (
        patch.get("thermal_boundary")
        or patch.get("boundary")
        or spec_ir.operating_point.heated_boundary
    )

    if target_q is not None or heat_flux is not None:
        if not spec_ir.regime.energy:
            checks.append(
                {
                    "check": "heat_load_consistency",
                    "verdict": Verdict.NOT_APPLICABLE.value,
                    "reason": "isothermal_regime",
                }
            )
        elif target_q is not None and heat_flux is not None:
            if (
                thermal_boundary not in areas
                or not is_finite_number(areas.get(thermal_boundary))
                or float(areas[thermal_boundary]) <= 0
            ):
                verdict_val = Verdict.BLOCKED.value if strict_missing_areas else Verdict.UNKNOWN.value
                entry = {
                    "check": "heat_load_consistency",
                    "verdict": verdict_val,
                    "reason": "missing_or_invalid_thermal_boundary_area",
                    "boundary": thermal_boundary,
                }
                if strict_missing_areas:
                    repair = {
                        "field": "boundary_areas",
                        "boundary": thermal_boundary,
                        "reason": (
                            "Frozen spec requires thermal heat-load verification; provide positive boundary_areas "
                            "or register them in a mesh transaction before applying heat_flux_w_m2."
                        ),
                    }
                    repairs.append(repair)
                    entry["repair"] = repair
                checks.append(entry)
            elif not is_finite_number(target_q) or float(target_q) == 0:
                checks.append(
                    {
                        "check": "heat_load_consistency",
                        "verdict": Verdict.UNKNOWN.value,
                        "reason": "invalid_target_heat_load",
                    }
                )
            else:
                area_val = float(areas[thermal_boundary])
                flux_val = float(heat_flux)
                target_val = float(target_q)
                implied_q = area_val * flux_val
                rel_err = abs(implied_q - target_val) / abs(target_val)
                rel_tol = spec_ir.tolerances.heat_load_rel_tol
                if rel_err > rel_tol:
                    suggested_flux = target_val / area_val
                    repair = {
                        "field": "heat_flux_w_m2",
                        "boundary": thermal_boundary,
                        "current_value": flux_val,
                        "suggested_value": round(suggested_flux, 8),
                        "unit": "W/m^2",
                        "reason": (
                            f"implied heat load {implied_q:.6g} W differs from target "
                            f"{target_val:.6g} W by {rel_err:.2%}"
                        ),
                    }
                    repairs.append(repair)
                    checks.append(
                        {
                            "check": "heat_load_consistency",
                            "verdict": Verdict.BLOCKED.value,
                            "implied_heat_load_w": implied_q,
                            "target_heat_load_w": target_val,
                            "relative_error": rel_err,
                            "relative_tolerance": rel_tol,
                            "repair": repair,
                        }
                    )
                else:
                    checks.append(
                        {
                            "check": "heat_load_consistency",
                            "verdict": MECHANICAL_MAX_VERDICT.value,
                            "implied_heat_load_w": implied_q,
                            "target_heat_load_w": target_val,
                            "relative_error": rel_err,
                            "relative_tolerance": rel_tol,
                        }
                    )

    # 4. High-frequency Fluent 24.2 API pitfall guards (deterministic, zero memory lookup needed)
    rake_pts = patch.get("rake_points", patch.get("number_of_points"))
    if rake_pts is not None:
        if not is_finite_number(rake_pts) or int(rake_pts) < 2 or int(rake_pts) > 1000:
            suggested = 1000 if (is_finite_number(rake_pts) and int(rake_pts) > 1000) else 2
            rep = {
                "pitfall_id": "PF-RAKE-POINTS-LIMIT-1000",
                "field": "number_of_points",
                "current_value": rake_pts,
                "suggested_value": suggested,
                "reason": "Fluent rake number_of_points must be within [2, 1000].",
            }
            repairs.append(rep)
            checks.append({"check": "rake_points_limit", "verdict": Verdict.BLOCKED.value, "repair": rep})

    if str(patch.get("boundary_type", "")).strip().lower() == "pressure-outlet" and "species_mass_fraction" in patch:
        rep = {
            "pitfall_id": "PF-OUTLET-BACKFLOW-SPECIES",
            "field": "species_mass_fraction",
            "suggested_field": "backflow_species_mass_fraction",
            "reason": "Pressure-outlet uses backflow_species_mass_fraction instead of species_mass_fraction.",
        }
        repairs.append(rep)
        checks.append({"check": "outlet_backflow_species_key", "verdict": Verdict.BLOCKED.value, "repair": rep})

    if "tliquidus" in patch:
        rep = {
            "pitfall_id": "PF-SOLIDIFICATION-TYPO-DELH",
            "field": "tliquidus",
            "suggested_field": "tliqidus",
            "reason": "Fluent solidification liquidus key is spelled 'tliqidus' (missing second 'u').",
        }
        repairs.append(rep)
        checks.append({"check": "solidification_key_spelling", "verdict": Verdict.BLOCKED.value, "repair": rep})

    if patch.get("species_transport") is True and str(patch.get("mixture_density_option", "")).strip().lower() == "constant":
        rep = {
            "pitfall_id": "PF-SPECIES-MIXTURE-DENSITY",
            "field": "mixture_density_option",
            "current_value": "constant",
            "suggested_value": "volume-weighted-mixing-law",
            "reason": "With species-transport enabled in Fluent 24.2 SP0, mixture-template density cannot stay 'constant'.",
        }
        repairs.append(rep)
        checks.append({"check": "species_mixture_density_option", "verdict": Verdict.BLOCKED.value, "repair": rep})

    verdicts = [item["verdict"] for item in checks]
    if Verdict.BLOCKED.value in verdicts or Verdict.FAIL.value in verdicts:
        overall = Verdict.BLOCKED
    elif Verdict.UNKNOWN.value in verdicts:
        overall = Verdict.UNKNOWN
    elif MECHANICAL_MAX_VERDICT.value in verdicts:
        overall = MECHANICAL_MAX_VERDICT
    else:
        overall = Verdict.NOT_APPLICABLE

    return {
        "overall_verdict": overall.value,
        "checks": checks,
        "repairs": repairs,
    }

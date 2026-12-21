"""Host-frozen physical specification compiler and post-solve reconciler."""
from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from omp_platform.store.run_store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

SPEC_SNAPSHOT_SCHEMA_VERSION = "1.0.0"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_finite_number(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def freeze_spec_snapshot(project_json_path: str | Path, run_dir: str | Path) -> dict[str, Any]:
    """Read project.json and freeze an immutable snapshot under run_dir/input/spec-snapshot.json."""
    src = Path(project_json_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Spec file not found: {src}")
    raw_spec = json.loads(src.read_text(encoding="utf-8"))
    if not isinstance(raw_spec, dict):
        raise ValueError("project.json must contain a JSON object")

    spec_hash = sha256_file(src)
    snapshot = {
        "schema_version": SPEC_SNAPSHOT_SCHEMA_VERSION,
        "source_name": src.name,
        "spec_sha256": spec_hash,
        "frozen_at_utc": _utc_now(),
        "spec": raw_spec,
    }
    target = Path(run_dir).resolve() / "input" / "spec-snapshot.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return snapshot


def check_spec_drift(project_json_path: str | Path, frozen_sha256: str) -> dict[str, Any]:
    """Verify that project.json has not changed since the run snapshot was frozen."""
    src = Path(project_json_path).resolve()
    if not src.is_file():
        return {
            "drifted": True,
            "reason": "spec_missing",
            "expected_sha256": frozen_sha256,
            "actual_sha256": None,
        }
    actual = sha256_file(src)
    if actual != frozen_sha256:
        return {
            "drifted": True,
            "reason": "spec_drift",
            "expected_sha256": frozen_sha256,
            "actual_sha256": actual,
        }
    return {
        "drifted": False,
        "reason": None,
        "expected_sha256": frozen_sha256,
        "actual_sha256": actual,
    }


def _scan_non_finite(obj: Any, prefix: str = "") -> list[str]:
    bad: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            bad.extend(_scan_non_finite(value, path))
    elif isinstance(obj, (list, tuple)):
        for idx, value in enumerate(obj):
            bad.extend(_scan_non_finite(value, f"{prefix}[{idx}]"))
    elif isinstance(obj, float) and not math.isfinite(obj):
        bad.append(prefix or "<root>")
    return bad


def precheck_transaction(
    spec: dict[str, Any],
    patch: dict[str, Any],
    boundary_areas: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Pre-check a proposed Fluent patch against frozen physical specifications.

    Returns a structured dict with per-check verdicts, repair suggestions, and overall verdict.
    """
    areas = boundary_areas or {}
    regime = spec.get("regime") if isinstance(spec.get("regime"), dict) else {}
    tolerances = spec.get("tolerances") if isinstance(spec.get("tolerances"), dict) else {}
    fluid = spec.get("fluid") if isinstance(spec.get("fluid"), dict) else {}

    is_thermal = bool(regime.get("energy", False))
    is_compressible = bool(regime.get("compressible", False))

    checks: list[dict[str, Any]] = []
    repairs: list[dict[str, Any]] = []

    # 1. Non-finite numeric guard across entire patch
    non_finite_fields = _scan_non_finite(patch)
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

    operating_point = spec.get("operating_point") if isinstance(spec.get("operating_point"), dict) else {}

    # 2. Mass-flow dimensional consistency check
    target_mdot = spec.get("target_mass_flow_kg_s")
    if target_mdot is None:
        target_mdot = operating_point.get("target_mass_flow_kg_s")
    inlet_name = patch.get("boundary") or spec.get("inlet_boundary") or operating_point.get("inlet_boundary")
    velocity = patch.get("velocity_m_s")
    rho = patch.get("density_kg_m3", fluid.get("density_kg_m3"))

    if target_mdot is not None and velocity is not None:
        if is_compressible and not bool(regime.get("allow_incompressible_mass_check", False)):
            checks.append(
                {
                    "check": "inlet_mass_flow_consistency",
                    "verdict": Verdict.NOT_APPLICABLE.value,
                    "reason": "compressible_regime_requires_state_dependent_density",
                }
            )
        elif not _is_finite_number(target_mdot) or float(target_mdot) <= 0:
            checks.append(
                {
                    "check": "inlet_mass_flow_consistency",
                    "verdict": Verdict.UNKNOWN.value,
                    "reason": "invalid_target_mass_flow",
                }
            )
        elif inlet_name not in areas or not _is_finite_number(areas.get(inlet_name)) or float(areas[inlet_name]) <= 0:
            checks.append(
                {
                    "check": "inlet_mass_flow_consistency",
                    "verdict": Verdict.UNKNOWN.value,
                    "reason": "missing_or_invalid_boundary_area",
                    "boundary": inlet_name,
                }
            )
        elif not _is_finite_number(rho) or float(rho) <= 0:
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
            rel_tol = float(tolerances.get("mass_flow_rel_tol", 0.02))
            if rel_err > rel_tol:
                suggested_v = target_val / (rho_val * area_val)
                repair = {
                    "field": "velocity_m_s",
                    "boundary": inlet_name,
                    "current_value": vel_val,
                    "suggested_value": round(suggested_v, 8),
                    "unit": "m/s",
                    "reason": f"implied mass flow {implied_mdot:.6g} kg/s differs from target {target_val:.6g} kg/s by {rel_err:.2%}",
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
    target_q = spec.get("target_heat_load_w")
    if target_q is None:
        target_q = operating_point.get("target_heat_load_w")
    heat_flux = patch.get("heat_flux_w_m2")
    thermal_boundary = (
        patch.get("thermal_boundary")
        or patch.get("boundary")
        or spec.get("heated_boundary")
        or operating_point.get("heated_boundary")
    )

    if target_q is not None or heat_flux is not None:
        if not is_thermal:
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
                or not _is_finite_number(areas.get(thermal_boundary))
                or float(areas[thermal_boundary]) <= 0
            ):
                checks.append(
                    {
                        "check": "heat_load_consistency",
                        "verdict": Verdict.UNKNOWN.value,
                        "reason": "missing_or_invalid_thermal_boundary_area",
                        "boundary": thermal_boundary,
                    }
                )
            elif not _is_finite_number(target_q) or float(target_q) == 0:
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
                rel_tol = float(tolerances.get("heat_load_rel_tol", 0.02))
                if rel_err > rel_tol:
                    suggested_flux = target_val / area_val
                    repair = {
                        "field": "heat_flux_w_m2",
                        "boundary": thermal_boundary,
                        "current_value": flux_val,
                        "suggested_value": round(suggested_flux, 8),
                        "unit": "W/m^2",
                        "reason": f"implied heat load {implied_q:.6g} W differs from target {target_val:.6g} W by {rel_err:.2%}",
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
        if not _is_finite_number(rake_pts) or int(rake_pts) < 2 or int(rake_pts) > 1000:
            suggested = 1000 if (_is_finite_number(rake_pts) and int(rake_pts) > 1000) else 2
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


def reconcile_post_solve(
    spec: dict[str, Any],
    observed_metrics: dict[str, Any],
) -> dict[str, Any]:
    """Reconcile post-solve conservation and wall metrics against frozen spec tolerances."""
    regime = spec.get("regime") if isinstance(spec.get("regime"), dict) else {}
    tolerances = spec.get("tolerances") if isinstance(spec.get("tolerances"), dict) else {}
    is_thermal = bool(regime.get("energy", False))
    is_turbulent = bool(regime.get("turbulent", True))

    matrix: list[dict[str, Any]] = []

    # 1. Mass conservation
    mass_tol = tolerances.get("mass_balance_rel_tol")
    if mass_tol is not None:
        obs_mass = observed_metrics.get("mass_balance_rel_err")
        if not _is_finite_number(obs_mass):
            matrix.append(
                {
                    "metric": "mass_balance_rel_err",
                    "observed": obs_mass,
                    "tolerance": float(mass_tol),
                    "verdict": Verdict.UNKNOWN.value,
                }
            )
        else:
            ok = abs(float(obs_mass)) <= float(mass_tol)
            matrix.append(
                {
                    "metric": "mass_balance_rel_err",
                    "observed": float(obs_mass),
                    "tolerance": float(mass_tol),
                    "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                }
            )

    # 2. Energy conservation
    energy_tol = tolerances.get("energy_balance_rel_tol")
    if energy_tol is not None:
        if not is_thermal:
            matrix.append(
                {
                    "metric": "energy_balance_rel_err",
                    "observed": None,
                    "tolerance": float(energy_tol),
                    "verdict": Verdict.NOT_APPLICABLE.value,
                }
            )
        else:
            obs_energy = observed_metrics.get("energy_balance_rel_err")
            if not _is_finite_number(obs_energy):
                matrix.append(
                    {
                        "metric": "energy_balance_rel_err",
                        "observed": obs_energy,
                        "tolerance": float(energy_tol),
                        "verdict": Verdict.UNKNOWN.value,
                    }
                )
            else:
                ok = abs(float(obs_energy)) <= float(energy_tol)
                matrix.append(
                    {
                        "metric": "energy_balance_rel_err",
                        "observed": float(obs_energy),
                        "tolerance": float(energy_tol),
                        "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                    }
                )

    # 3. Wall y+ check
    yplus_max_tol = tolerances.get("yplus_max")
    yplus_min_tol = tolerances.get("yplus_min")
    if yplus_max_tol is not None or yplus_min_tol is not None:
        if not is_turbulent:
            matrix.append(
                {
                    "metric": "yplus",
                    "observed": None,
                    "tolerance": {"min": yplus_min_tol, "max": yplus_max_tol},
                    "verdict": Verdict.NOT_APPLICABLE.value,
                }
            )
        else:
            obs_yplus_max = observed_metrics.get("yplus_max")
            obs_yplus_min = observed_metrics.get("yplus_min")
            missing_max = yplus_max_tol is not None and not _is_finite_number(obs_yplus_max)
            missing_min = yplus_min_tol is not None and not _is_finite_number(obs_yplus_min)
            if missing_max or missing_min:
                matrix.append(
                    {
                        "metric": "yplus",
                        "observed": {"min": obs_yplus_min, "max": obs_yplus_max},
                        "tolerance": {"min": yplus_min_tol, "max": yplus_max_tol},
                        "verdict": Verdict.UNKNOWN.value,
                    }
                )
            else:
                ok = True
                if yplus_max_tol is not None and float(obs_yplus_max) > float(yplus_max_tol):
                    ok = False
                if yplus_min_tol is not None and float(obs_yplus_min) < float(yplus_min_tol):
                    ok = False
                matrix.append(
                    {
                        "metric": "yplus",
                        "observed": {"min": obs_yplus_min, "max": obs_yplus_max},
                        "tolerance": {"min": yplus_min_tol, "max": yplus_max_tol},
                        "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
                    }
                )

    verdicts = [row["verdict"] for row in matrix]
    if Verdict.FAIL.value in verdicts:
        overall = Verdict.FAIL
    elif Verdict.UNKNOWN.value in verdicts:
        overall = Verdict.UNKNOWN
    elif MECHANICAL_MAX_VERDICT.value in verdicts:
        overall = MECHANICAL_MAX_VERDICT
    else:
        overall = Verdict.NOT_APPLICABLE

    return {
        "overall_verdict": overall.value,
        "matrix": matrix,
    }

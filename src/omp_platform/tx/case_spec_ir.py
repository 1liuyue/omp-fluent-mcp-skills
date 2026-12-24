"""Typed CaseSpecIR single-source-of-truth compiler for CFD transactions.

Unifies:
1. Frozen physical specification normalization (``CaseSpecIR``),
2. Physical conservation & Fluent 24.2 API pitfall pre-checks,
3. Deterministic ordered backend operation compilation (``PatchOp``), and
4. Canonical ``expected_readback`` derivation.

Zero third-party runtime dependencies (stdlib dataclasses only) so Suite A
offline release gates run in bare Python 3.12+ environments.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

LIVE_PYFLUENT_PATCH_KEYS: frozenset[str] = frozenset(
    {
        "iterations",
        "turbulence_model",
        "energy_enabled",
        "boundary",
        "thermal_boundary",
        "velocity_m_s",
        "mass_flow_kg_s",
        "heat_flux_w_m2",
    }
)

CANONICAL_TURBULENCE_MODELS: frozenset[str] = frozenset(
    {
        "laminar",
        "sst-k-omega",
        "k-omega-sst",
        "k-epsilon-realizable",
    }
)


def is_finite_number(value: Any) -> bool:
    """Return True iff value is a finite int/float (excluding bool)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def scan_non_finite(obj: Any, prefix: str = "") -> list[str]:
    """Recursively locate any NaN/Inf float paths in a nested payload."""
    bad: list[str] = []
    if isinstance(obj, dict):
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            bad.extend(scan_non_finite(value, path))
    elif isinstance(obj, (list, tuple)):
        for idx, value in enumerate(obj):
            bad.extend(scan_non_finite(value, f"{prefix}[{idx}]"))
    elif isinstance(obj, float) and not math.isfinite(obj):
        bad.append(prefix or "<root>")
    return bad


def _opt_float(val: Any) -> float | None:
    if val is None:
        return None
    if not is_finite_number(val):
        return None
    return float(val)


def _opt_str(val: Any) -> str | None:
    if val is None:
        return None
    text = str(val).strip()
    return text or None


@dataclass(frozen=True)
class FluidSpec:
    density_kg_m3: float | None = None
    viscosity_pa_s: float | None = None
    specific_heat_j_kg_k: float | None = None
    thermal_conductivity_w_m_k: float | None = None


@dataclass(frozen=True)
class RegimeSpec:
    energy: bool = False
    compressible: bool = False
    turbulent: bool = True
    allow_incompressible_mass_check: bool = False


@dataclass(frozen=True)
class TolerancesSpec:
    mass_flow_rel_tol: float = 0.02
    heat_load_rel_tol: float = 0.02
    mass_balance_rel_tol: float | None = None
    energy_balance_rel_tol: float | None = None
    energy_balance_abs_tol_w: float | None = None
    yplus_max: float | None = None
    yplus_min: float | None = None


@dataclass(frozen=True)
class OperatingPointSpec:
    target_mass_flow_kg_s: float | None = None
    target_heat_load_w: float | None = None
    inlet_boundary: str | None = None
    heated_boundary: str | None = None


@dataclass(frozen=True)
class CaseSpecIR:
    """Normalized, immutable representation of a frozen physical specification."""

    fluid: FluidSpec = field(default_factory=FluidSpec)
    regime: RegimeSpec = field(default_factory=RegimeSpec)
    tolerances: TolerancesSpec = field(default_factory=TolerancesSpec)
    operating_point: OperatingPointSpec = field(default_factory=OperatingPointSpec)
    raw_target_mass_flow: Any = None
    raw_target_heat_load: Any = None
    raw_density: Any = None
    extras: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_raw(cls, spec: dict[str, Any] | "CaseSpecIR") -> "CaseSpecIR":
        if isinstance(spec, cls):
            return spec
        if not isinstance(spec, dict):
            raise ValueError("spec must be a dict or CaseSpecIR")

        for section in ("fluid", "regime", "tolerances", "operating_point"):
            if section in spec and not isinstance(spec[section], dict):
                raise ValueError(f"{section} must be an object")
        for key, value in spec.get("regime", {}).items():
            if key in RegimeSpec.__dataclass_fields__ and not isinstance(value, bool):
                raise ValueError(f"regime.{key} must be boolean")
        for key, value in spec.get("tolerances", {}).items():
            if key in TolerancesSpec.__dataclass_fields__:
                if value is None and key not in {"mass_flow_rel_tol", "heat_load_rel_tol"}:
                    continue
                if not is_finite_number(value) or value < 0:
                    raise ValueError(f"tolerances.{key} must be finite and non-negative")
        fluid_raw = spec.get("fluid", {})
        regime_raw = spec.get("regime", {})
        tol_raw = spec.get("tolerances", {})
        op_raw = spec.get("operating_point", {})

        raw_mdot = spec.get("target_mass_flow_kg_s")
        if raw_mdot is None:
            raw_mdot = op_raw.get("target_mass_flow_kg_s")

        raw_q = spec.get("target_heat_load_w")
        if raw_q is None:
            raw_q = op_raw.get("target_heat_load_w")

        inlet_b = _opt_str(spec.get("inlet_boundary") or op_raw.get("inlet_boundary"))
        heated_b = _opt_str(spec.get("heated_boundary") or op_raw.get("heated_boundary"))

        known_keys = {
            "fluid",
            "regime",
            "tolerances",
            "operating_point",
            "target_mass_flow_kg_s",
            "target_heat_load_w",
            "inlet_boundary",
            "heated_boundary",
        }
        extras = {k: v for k, v in spec.items() if k not in known_keys}
        if spec.get('schema_version') == 2:
            extras['material_spec'] = fluid_raw
        if spec.get('schema_version') in (2, 3):
            extras['balance_limits'] = tol_raw

        return cls(
            fluid=FluidSpec(
                density_kg_m3=_opt_float(fluid_raw.get("density_kg_m3")),
                viscosity_pa_s=_opt_float(fluid_raw.get("viscosity_pa_s")),
                specific_heat_j_kg_k=_opt_float(fluid_raw.get("specific_heat_j_kg_k")),
                thermal_conductivity_w_m_k=_opt_float(fluid_raw.get("thermal_conductivity_w_m_k")),
            ),
            regime=RegimeSpec(
                energy=bool(regime_raw.get("energy", False)),
                compressible=bool(regime_raw.get("compressible", False)),
                turbulent=bool(regime_raw.get("turbulent", True)),
                allow_incompressible_mass_check=bool(regime_raw.get("allow_incompressible_mass_check", False)),
            ),
            tolerances=TolerancesSpec(
                mass_flow_rel_tol=float(tol_raw.get("mass_flow_rel_tol", 0.02)),
                heat_load_rel_tol=float(tol_raw.get("heat_load_rel_tol", 0.02)),
                mass_balance_rel_tol=_opt_float(tol_raw.get("mass_balance_rel_tol")),
                energy_balance_rel_tol=_opt_float(tol_raw.get("energy_balance_rel_tol")),
                energy_balance_abs_tol_w=_opt_float(tol_raw.get('energy_balance_abs_tol_w')),
                yplus_max=_opt_float(tol_raw.get("yplus_max")),
                yplus_min=_opt_float(tol_raw.get("yplus_min")),
            ),
            operating_point=OperatingPointSpec(
                target_mass_flow_kg_s=_opt_float(raw_mdot),
                target_heat_load_w=_opt_float(raw_q),
                inlet_boundary=inlet_b,
                heated_boundary=heated_b,
            ),
            raw_target_mass_flow=raw_mdot,
            raw_target_heat_load=raw_q,
            raw_density=fluid_raw.get("density_kg_m3"),
            extras=extras,
        )


@dataclass(frozen=True)
class PatchOp:
    """Single ordered solver mutation compiled from a transaction patch."""

    op_type: str
    order: int
    params: dict[str, Any]
    boundary: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "op_type": self.op_type,
            "order": self.order,
            "params": dict(self.params),
        }
        if self.boundary is not None:
            out["boundary"] = self.boundary
        return out


@dataclass(frozen=True)
class CompiledTransactionPlan:
    """Unified compiler artifact for precheck, ordered ops, and expected readback."""

    spec_ir: CaseSpecIR
    normalized_patch: dict[str, Any]
    ops: list[PatchOp]
    expected_readback: dict[str, Any]
    precheck: dict[str, Any]
    boundary_areas: dict[str, float]
    context: dict[str, Any] = field(default_factory=dict)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "compiled_ops": [op.to_dict() for op in self.ops],
            "expected_readback": dict(self.expected_readback),
            "precheck": self.precheck,
            "boundary_areas": dict(self.boundary_areas),
        }


def compile_patch_ops(patch: dict[str, Any]) -> list[PatchOp]:
    """Validate and compile a patch dict into deterministically ordered PatchOps.

    Execution order invariant:
    10: setup_energy
    15: setup_turbulence
    20: boundary conditions (velocity_inlet / mass_flow_inlet / wall heat_flux)
    30: run_iterations
    """
    if not isinstance(patch, dict):
        raise ValueError("patch must be a dictionary")

    unsupported = sorted(set(patch.keys()) - LIVE_PYFLUENT_PATCH_KEYS)
    if unsupported:
        raise ValueError(f"unsupported_patch_keys: {unsupported}")
    for key in ("boundary", "thermal_boundary"):
        if key in patch and (not isinstance(patch[key], str) or not patch[key].strip()):
            raise ValueError(f"{key} must be a non-empty string")
    if "thermal_boundary" in patch and "heat_flux_w_m2" not in patch:
        raise ValueError("thermal_boundary requires heat_flux_w_m2")
    if "boundary" in patch and not ({"mass_flow_kg_s", "velocity_m_s"} & patch.keys()) and (
        "heat_flux_w_m2" not in patch or "thermal_boundary" in patch
    ):
        raise ValueError("boundary requires an inlet condition or wall heat flux")

    ops: list[PatchOp] = []
    boundary = _opt_str(patch.get("boundary"))
    thermal_boundary = _opt_str(patch.get("thermal_boundary")) or boundary

    if "energy_enabled" in patch:
        if not isinstance(patch["energy_enabled"], bool):
            raise ValueError("energy_enabled must be a boolean")
        ops.append(PatchOp(op_type="setup_energy", order=10, params={"enabled": patch["energy_enabled"]}))

    if "turbulence_model" in patch:
        tm = str(patch["turbulence_model"]).strip().lower()
        if tm not in CANONICAL_TURBULENCE_MODELS:
            raise ValueError(f"Unsupported turbulence_model: {tm!r}")
        model = "sst-k-omega" if tm == "k-omega-sst" else tm
        ops.append(PatchOp(op_type="setup_turbulence", order=15, params={"model": model}))

    if "velocity_m_s" in patch and "mass_flow_kg_s" in patch:
        raise ValueError("Cannot specify both 'velocity_m_s' and 'mass_flow_kg_s' in the same patch")

    if "velocity_m_s" in patch:
        if not boundary:
            raise ValueError("velocity_m_s requires a non-empty 'boundary' name")
        if not is_finite_number(patch["velocity_m_s"]):
            raise ValueError("velocity_m_s must be a finite number")
        ops.append(
            PatchOp(
                op_type="set_velocity_inlet",
                order=20,
                boundary=boundary,
                params={"velocity_m_s": float(patch["velocity_m_s"])},
            )
        )

    if "mass_flow_kg_s" in patch:
        if not boundary:
            raise ValueError("mass_flow_kg_s requires a non-empty 'boundary' name")
        if not is_finite_number(patch["mass_flow_kg_s"]):
            raise ValueError("mass_flow_kg_s must be a finite number")
        ops.append(
            PatchOp(
                op_type="set_mass_flow_inlet",
                order=20,
                boundary=boundary,
                params={"mass_flow_kg_s": float(patch["mass_flow_kg_s"])},
            )
        )

    if "heat_flux_w_m2" in patch:
        if not thermal_boundary:
            raise ValueError("heat_flux_w_m2 requires a non-empty 'thermal_boundary' or 'boundary' name")
        if not is_finite_number(patch["heat_flux_w_m2"]):
            raise ValueError("heat_flux_w_m2 must be a finite number")
        ops.append(
            PatchOp(
                op_type="set_wall_heat_flux",
                order=20,
                boundary=thermal_boundary,
                params={"heat_flux_w_m2": float(patch["heat_flux_w_m2"])},
            )
        )

    if "iterations" in patch:
        iters = patch["iterations"]
        if type(iters) is not int or iters <= 0:
            raise ValueError("iterations must be a positive integer")
        ops.append(PatchOp(op_type="run_iterations", order=30, params={"iterations": iters}))

    if not ops:
        raise ValueError("patch must contain a solver operation")
    ops.sort(key=lambda op: (op.order, op.op_type, op.boundary or ""))
    return ops


def evaluate_precheck(
    spec_ir: CaseSpecIR,
    patch: dict[str, Any],
    *,
    boundary_areas: dict[str, float] | None = None,
    strict_missing_areas: bool = False,
) -> dict[str, Any]:
    """Run physical conservation and Fluent 24.2 pitfall checks against CaseSpecIR."""
    if spec_ir.extras.get('schema_version') == 3:
        from .regional_setup import regional_precheck
        return regional_precheck(spec_ir.extras, patch, boundary_areas)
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


class UnsupportedRoute(ValueError):
    def __init__(self, issues: list[dict[str, str]]) -> None:
        self.issues = issues
        super().__init__('; '.join(f"{i['field']}: {i['message']}" for i in issues))


def regional_execution_issue() -> dict[str, str]:
    return dict(field='schema_version', code='regional_spec_only',
                message='Regional intent alone does not authorize setup, meshing or solving')


def check_execution_route(spec: CaseSpecIR, *, solve: bool, generated_mesh: bool = False) -> None:
    """Check declared intent before freeze and the actual solver source at preview."""
    if spec.extras.get('schema_version') == 3:
        raise UnsupportedRoute([regional_execution_issue()])
    issues = []
    # A mesh recipe consumes CAD or an external mesh, not the eventual solver input.
    if not generated_mesh:
        source = spec.extras['source']
        if source['coord_unit'] != 'm':
            issues.append(dict(field='source.coord_unit', code='solver_requires_si',
                               message='solver import currently requires SI mesh coordinates; no implicit scaling'))
        if source['kind'] not in {'mesh', 'case', 'case_data'}:
            issues.append(dict(field='source.kind', code='unsupported_solver_source',
                               message='expected mesh, case or case_data'))
    if solve:
        if not spec.extras.get('solution'):
            raise ValueError('solve_spec requires a frozen solution schedule')
        kinds = {bc['kind'] for bc in spec.extras['boundaries'].values()}
        if not any(k.endswith('-inlet') for k in kinds) or 'pressure-outlet' not in kinds:
            issues.append(dict(field='boundaries', code='unsupported_flow_topology',
                               message='Steady internal flow requires inlets and a pressure outlet'))
    if issues:
        raise UnsupportedRoute(issues)


def compile_transaction_plan(
    spec: dict[str, Any] | CaseSpecIR,
    patch: dict[str, Any],
    *,
    boundary_areas: dict[str, float] | None = None,
    strict_missing_areas: bool = False,
    registered_source: str | None = None,
) -> CompiledTransactionPlan:
    """Compile once per request. A blocked physical precheck never carries executable ops."""
    spec_ir = CaseSpecIR.from_raw(spec)
    if not isinstance(patch, dict):
        raise ValueError("patch must be an object")
    if spec_ir.extras.get('schema_version') == 3:
        from .regional_setup import compile_setup
        return compile_setup(spec_ir, patch, registered_source, boundary_areas)
    if boundary_areas is not None and not isinstance(boundary_areas, dict):
        raise ValueError("boundary_areas must be an object")
    areas = {}
    for name, value in (boundary_areas or {}).items():
        if not isinstance(name, str) or not name.strip() or not is_finite_number(value) or value <= 0:
            raise ValueError(f"boundary_areas.{name} requires a positive finite area in m²")
        areas[name] = float(value)
    if patch.keys() == {'build_mesh'}:
        if patch['build_mesh'] is not True or not registered_source or not spec_ir.extras.get('mesh') or areas:
            raise ValueError('build_mesh requires the frozen recipe and registered input only')
        cfg = spec_ir.extras
        params = dict(recipe=cfg['mesh'], source_path=registered_source, sha256=cfg['source']['sha256'],
                      zones={r:b['zone'] for r,b in cfg['bindings'].items()},
                      kinds={r:b['kind'] for r,b in cfg['boundaries'].items()},region=next(iter(cfg['regions'])))
        return CompiledTransactionPlan(spec_ir, patch, [PatchOp('build_mesh',0,params)],
                                       {'input_sha256':params['sha256']}, evaluate_precheck(spec_ir,{}), {})
    if spec_ir.extras.get('mesh') and patch.keys() not in ({'solve_spec'},{'load_source'}):
        raise ValueError('generated mesh areas and physics require a fresh run')
    if patch.keys() == {"register_boundary_areas"}:
        if patch["register_boundary_areas"] is not True or not areas:
            raise ValueError("register_boundary_areas requires true and non-empty boundary_areas in m²")
        bindings = spec_ir.extras.get("bindings")
        if bindings and areas.keys() - {b["zone"] for b in bindings.values()}:
            raise ValueError("boundary_areas includes a zone outside the frozen bindings")
        op = PatchOp("register_boundary_areas", 0, {"boundary_areas": areas})
        return CompiledTransactionPlan(spec_ir, patch, [op], {"boundary_areas": areas},
                                       evaluate_precheck(spec_ir, {}), areas)
    if patch.keys() == {"recovery"}:
        request = patch["recovery"]
        allowed = {"symptom", "current_residual", "proposed_changes", "proposed_action"}
        if (not isinstance(request, dict) or request.keys() - allowed
                or not isinstance(request.get("symptom"), str) or not request["symptom"].strip()
                or not is_finite_number(request.get("current_residual"))
                or not isinstance(request.get("proposed_action", ""), str)):
            raise ValueError("recovery requires symptom, finite current_residual and proposed_changes")
        changes = request.get("proposed_changes")
        if not isinstance(changes, dict) or len(changes) != 1:
            raise ValueError("recovery requires exactly one adjustment")
        key, value = next(iter(changes.items()))
        if key not in {"urf_momentum", "urf_pressure"} or not is_finite_number(value) or not 0 < value <= 1:
            raise ValueError("recovery permits one momentum or pressure relaxation factor in (0, 1]")
        op = PatchOp("set_relaxation", 15, {"name": key, "value": float(value)})
        return CompiledTransactionPlan(spec_ir, patch, [op], dict(changes), evaluate_precheck(spec_ir, {}), areas)
    if patch.keys() in ({"load_source"}, {"solve_spec"}):
        source = spec_ir.extras.get("source")
        if next(iter(patch.values())) is not True or not registered_source or not isinstance(source, dict):
            raise ValueError("load_source requires true and a verified registered project source")
        check_execution_route(spec_ir, solve='solve_spec' in patch)
        kind = source["kind"]
        op = PatchOp(f"load_{kind}", 0, {"source_path": registered_source, "sha256": source["sha256"],
                                         "dimension": source["dimension"]})
        zones = {v["zone"]: spec_ir.extras["boundaries"][role]["kind"] for role, v in spec_ir.extras["bindings"].items()}
        expected = {"source_sha256": source["sha256"], "cell_zones": sorted(spec_ir.extras["regions"]),
                    "boundary_zones": zones}
        if kind == "case_data":
            op.params["data_sha256"] = source["data_sha256"]
            expected.update(data_sha256=source["data_sha256"], solution_available=True)
        ops = [op]
        if "solve_spec" in patch:
            cfg = spec_ir.extras["solution"]
            physics = spec_ir.extras['physics']
            material = spec_ir.extras['material_spec']
            settings = {'physics': physics, 'material': material, 'regions': sorted(spec_ir.extras['regions']),
                        'conditions': {spec_ir.extras['bindings'][role]['zone']: bc
                                       for role, bc in sorted(spec_ir.extras['boundaries'].items())}}
            if source['dimension'] == 2:
                settings['planar'] = dict(physical_depth_m=source['planar_depth_m'],
                                          reference_depth_m=source.get('reference_depth_m', 1.),
                                          integral_scale=source.get('integral_scale', 1.))
            if 'prior_conditions' in source:
                settings['prior_conditions'] = source['prior_conditions']
            if 'residual_scaling' in cfg:
                settings['residual_basis'] = dict(scaling=cfg['residual_scaling'], normalize=cfg['normalize_residuals'])
                settings['residual_criteria'] = cfg['residual_criteria']
            ops.append(PatchOp('verify_setup' if kind == 'case_data' else 'configure_flow', 10, settings))
            if 'species' in material:
                ops.append(PatchOp('verify_species', 15, {'species': material['species']}))
            ops.append(PatchOp('setup_numerics', 20, {k: v for k, v in cfg.items() if k not in ('stages', 'initialization', 'initial_relaxation')}))
            if kind != 'case_data':
                ops.append(PatchOp('initialize', 25, {'method': cfg['initialization']}))
            if cfg.get('initial_relaxation'):
                key, value = next(iter(cfg['initial_relaxation'].items()))
                ops.append(PatchOp('set_relaxation', 27, {'name': key, 'value': value}))
            if any(s.get('monitor') for s in cfg['stages']):
                settings['tolerances'] = spec_ir.extras['balance_limits']
                settings['residual_criteria'] = cfg['residual_criteria']
                settings['roles'] = {role: binding['zone'] for role, binding in spec_ir.extras['bindings'].items()}
                settings['extra_reports'] = sorted({(settings['roles'][obs[key]], obs['field'])
                    for stage in cfg['stages'] for obs in stage.get('monitor', {}).get('observables', {}).values()
                    for key in ('role', 'reference_role') if key in obs
                    if obs['field'] in ('pressure_pa', 'speed_m_s')})
            for i, stage in enumerate(cfg['stages']):
                ops.append(PatchOp('solve_stage', 30+i, stage))
            ops.append(PatchOp('save_verify', 30+len(cfg['stages']), {}))
            expected.update(setup_verified=True, solution_available=True, stages_verified=len(cfg['stages']),
                            final_verified=True)
        return CompiledTransactionPlan(spec_ir, patch, ops, expected, evaluate_precheck(spec_ir, {}), areas)
    if {"velocity_m_s", "mass_flow_kg_s"} <= patch.keys():
        conflict = evaluate_precheck(spec_ir, patch, boundary_areas=areas, strict_missing_areas=strict_missing_areas)
        return CompiledTransactionPlan(spec_ir, dict(patch), [], {}, conflict, areas)
    ops = compile_patch_ops(patch)
    normalized = dict(patch)
    for key in ("boundary", "thermal_boundary"):
        if key in normalized:
            normalized[key] = normalized[key].strip()
    for op in ops:
        if op.op_type == "setup_turbulence":
            normalized["turbulence_model"] = op.params["model"]
        elif op.boundary is not None:
            normalized.update(op.params)
    if spec_ir.extras.get("schema_version") == 2:
        physics = spec_ir.extras["physics"]
        required = {"turbulence_model": physics["turbulence"], "energy_enabled": physics["energy"]}
        for key, value in required.items():
            if key in normalized and normalized[key] != value:
                raise ValueError(f"{key} conflicts with frozen physics")
        roles = {b["zone"]: role for role, b in spec_ir.extras["bindings"].items()}
        for op in ops:
            if op.boundary is None:
                continue
            role = roles.get(op.boundary)
            if role is None or any(spec_ir.extras["boundaries"][role].get(k) != v for k, v in op.params.items()):
                raise ValueError(f"boundary {op.boundary} conflicts with frozen role or condition")
    precheck = evaluate_precheck(spec_ir, normalized, boundary_areas=areas, strict_missing_areas=strict_missing_areas)
    if precheck["overall_verdict"] == Verdict.BLOCKED.value:
        ops = []
    return CompiledTransactionPlan(spec_ir, normalized, ops, dict(normalized), precheck, areas)

"""Typed CaseSpecIR immutable dataclasses, constants, and finite-number guards.

Zero third-party runtime dependencies (stdlib dataclasses only) so Suite A
offline release gates run in bare Python 3.12+ environments.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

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
            if spec.get('vof') and 'characteristic_length_m' in op_raw:
                extras['characteristic_length_m'] = op_raw['characteristic_length_m']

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


class UnsupportedRoute(ValueError):
    def __init__(self, issues: list[dict[str, str]]) -> None:
        self.issues = issues
        super().__init__('; '.join(f"{i['field']}: {i['message']}" for i in issues))


def regional_execution_issue() -> dict[str, str]:
    return dict(
        field='schema_version',
        code='regional_spec_only',
        message='Regional intent alone does not authorize setup, meshing or solving',
    )

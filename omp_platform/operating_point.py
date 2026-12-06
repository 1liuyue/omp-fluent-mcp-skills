"""L0 Operating-Point Conversion & Cross-Check (Normal <-> Actual Gas State).

Converts between standard/normal volumetric flow (Nm3/h, 273.15 K, 101325 Pa),
actual volumetric flow (m3/h, m3/s), mass flow (kg/s), and bulk velocity (m/s),
computing actual density, Sutherland viscosity, Reynolds number, Mach number,
and flagging conflicts when multiple redundant inputs disagree beyond tolerance.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any

R_UNIVERSAL = 8.314462618  # J/(mol*K)
T_NORMAL_K = 273.15
P_NORMAL_PA = 101325.0


def sutherland_viscosity(temp_k: float, mu0: float = 1.716e-5, t0: float = 273.15, s: float = 110.4) -> float:
    """Air/flue-gas dynamic viscosity [Pa*s] via Sutherland's law."""
    if temp_k <= 0:
        raise ValueError("temp_k must be positive")
    return mu0 * ((temp_k / t0) ** 1.5) * ((t0 + s) / (temp_k + s))


@dataclass
class OperatingPointReport:
    status: str  # "CONSISTENT" | "CONFLICT"
    temp_k: float
    pressure_pa: float
    molar_mass_kg_mol: float
    rho_normal_kg_m3: float
    rho_actual_kg_m3: float
    mu_pa_s: float
    area_m2: float
    hydraulic_diameter_m: float
    q_normal_nm3_h: float
    q_actual_m3_h: float
    q_actual_m3_s: float
    mass_flow_kg_s: float
    bulk_velocity_m_s: float
    reynolds: float
    mach: float
    compressible_recommended: bool
    conflicts: list[dict[str, Any]]
    notes: list[str]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def convert_and_crosscheck(
    *,
    temp_c: float | None = None,
    temp_k: float | None = None,
    pressure_pa: float = P_NORMAL_PA,
    molar_mass_g_mol: float = 28.96,
    gamma: float = 1.4,
    diameter_m: float | None = None,
    area_m2: float | None = None,
    q_normal_nm3_h: float | None = None,
    q_actual_m3_h: float | None = None,
    mass_flow_kg_s: float | None = None,
    bulk_velocity_m_s: float | None = None,
    h2o_vol_frac: float = 0.0,
    dry_basis_input: bool = False,
    tolerance_rel: float = 0.05,
) -> OperatingPointReport:
    """Convert flow quantities and cross-check any redundant specifications."""
    if temp_k is None:
        if temp_c is None:
            raise ValueError("Provide temp_c or temp_k")
        temp_k = temp_c + 273.15
    for name, val in (
        ("temp_k", temp_k),
        ("pressure_pa", pressure_pa),
        ("molar_mass_g_mol", molar_mass_g_mol),
        ("gamma", gamma),
        ("h2o_vol_frac", h2o_vol_frac),
        ("tolerance_rel", tolerance_rel),
        ("diameter_m", diameter_m),
        ("area_m2", area_m2),
        ("q_normal_nm3_h", q_normal_nm3_h),
        ("q_actual_m3_h", q_actual_m3_h),
        ("mass_flow_kg_s", mass_flow_kg_s),
        ("bulk_velocity_m_s", bulk_velocity_m_s),
    ):
        if val is not None and not math.isfinite(float(val)):
            raise ValueError(f"{name} must be finite, got {val!r}")
    if temp_k <= 0 or pressure_pa <= 0 or molar_mass_g_mol <= 0 or gamma <= 1.0:
        raise ValueError("temp_k, pressure_pa, molar_mass_g_mol must be positive and gamma > 1.0")
    if not (0.0 <= h2o_vol_frac < 1.0):
        raise ValueError("h2o_vol_frac must be in [0, 1)")

    if area_m2 is None:
        if diameter_m is None or diameter_m <= 0:
            raise ValueError("Provide positive diameter_m or area_m2")
        area_m2 = math.pi * (diameter_m ** 2) / 4.0
        dh = diameter_m
    else:
        if area_m2 <= 0:
            raise ValueError("area_m2 must be positive")
        dh = diameter_m if (diameter_m and diameter_m > 0) else math.sqrt(4.0 * area_m2 / math.pi)

    molar_mass_kg_mol = molar_mass_g_mol / 1000.0
    rho_n = (P_NORMAL_PA * molar_mass_kg_mol) / (R_UNIVERSAL * T_NORMAL_K)
    rho_a = (pressure_pa * molar_mass_kg_mol) / (R_UNIVERSAL * temp_k)
    mu = sutherland_viscosity(temp_k)
    r_specific = R_UNIVERSAL / molar_mass_kg_mol
    sound_speed = math.sqrt(gamma * r_specific * temp_k)

    # Normal -> Actual expansion factor (wet adjustment if dry-basis Nm3/h given)
    wet_factor = (1.0 / (1.0 - h2o_vol_frac)) if (dry_basis_input and h2o_vol_frac > 0.0) else 1.0
    norm_to_act = (temp_k / T_NORMAL_K) * (P_NORMAL_PA / pressure_pa) * wet_factor

    # Derive mass flow from every supplied flow specification
    derived_mdots: list[tuple[str, float]] = []
    notes: list[str] = []
    if q_normal_nm3_h is not None:
        q_act_s = (q_normal_nm3_h * norm_to_act) / 3600.0
        derived_mdots.append(("q_normal_nm3_h", q_act_s * rho_a))
        if dry_basis_input and h2o_vol_frac > 0.0:
            notes.append(f"Applied dry->wet volumetric factor 1/(1-{h2o_vol_frac:.3f})={wet_factor:.4f}")
    if q_actual_m3_h is not None:
        derived_mdots.append(("q_actual_m3_h", (q_actual_m3_h / 3600.0) * rho_a))
    if mass_flow_kg_s is not None:
        derived_mdots.append(("mass_flow_kg_s", float(mass_flow_kg_s)))
    if bulk_velocity_m_s is not None:
        derived_mdots.append(("bulk_velocity_m_s", float(bulk_velocity_m_s) * area_m2 * rho_a))

    if not derived_mdots:
        raise ValueError("Provide at least one flow specification (q_normal_nm3_h, q_actual_m3_h, mass_flow_kg_s, or bulk_velocity_m_s)")

    primary_name, mdot = derived_mdots[0]
    conflicts: list[dict[str, Any]] = []
    for name, other_mdot in derived_mdots[1:]:
        denom = max(abs(mdot), abs(other_mdot), 1e-12)
        rel_diff = abs(other_mdot - mdot) / denom
        if rel_diff > tolerance_rel:
            conflicts.append(
                {
                    "primary": primary_name,
                    "secondary": name,
                    "primary_mass_flow_kg_s": round(mdot, 6),
                    "secondary_mass_flow_kg_s": round(other_mdot, 6),
                    "rel_diff": round(rel_diff, 6),
                    "tolerance_rel": tolerance_rel,
                }
            )

    q_act_s = mdot / rho_a
    q_act_h = q_act_s * 3600.0
    q_norm_h = q_act_h / norm_to_act
    u_bulk = q_act_s / area_m2
    re = (rho_a * abs(u_bulk) * dh) / mu
    ma = abs(u_bulk) / sound_speed
    compressible = ma >= 0.3
    if compressible:
        notes.append(f"Ma={ma:.3f} >= 0.3: compressible density model recommended.")

    status = "CONFLICT" if conflicts else "CONSISTENT"
    return OperatingPointReport(
        status=status,
        temp_k=round(temp_k, 3),
        pressure_pa=round(pressure_pa, 2),
        molar_mass_kg_mol=round(molar_mass_kg_mol, 6),
        rho_normal_kg_m3=round(rho_n, 5),
        rho_actual_kg_m3=round(rho_a, 5),
        mu_pa_s=round(mu, 8),
        area_m2=round(area_m2, 6),
        hydraulic_diameter_m=round(dh, 6),
        q_normal_nm3_h=round(q_norm_h, 3),
        q_actual_m3_h=round(q_act_h, 3),
        q_actual_m3_s=round(q_act_s, 6),
        mass_flow_kg_s=round(mdot, 6),
        bulk_velocity_m_s=round(u_bulk, 5),
        reynolds=round(re, 2),
        mach=round(ma, 5),
        compressible_recommended=compressible,
        conflicts=conflicts,
        notes=notes,
    )

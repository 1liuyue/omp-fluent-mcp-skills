"""Deterministic CFD physics pre-calculator (standard library only, zero license).

Eliminates LLM mental-math errors for Reynolds number, target y+ first-cell
height, inlet turbulence boundary parameters (k, epsilon, omega), and
aerodynamic coefficients. Every output includes units and formula basis.

Usage:
    python cfd_calc.py reynolds --rho 1.225 --velocity 51.48 --length 1.0 --mu 1.789e-5
    python cfd_calc.py yplus --rho 1.225 --velocity 51.48 --length 1.0 --mu 1.789e-5 --target-yplus 1.0
    python cfd_calc.py inlet-turbulence --velocity 10.0 --hydraulic-diameter 0.5 --rho 1.225 --mu 1.789e-5
    python cfd_calc.py aero-coeffs --rho 1.225 --velocity 51.48 --area 1.0 --lift 1200 --drag 25
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from typing import Any

CMU = 0.09


def _pos(value: float, name: str) -> float:
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} must be a positive finite number, got {value!r}")
    return float(value)


def _finite(value: float, name: str) -> float:
    if not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number, got {value!r}")
    return float(value)


def calc_reynolds(
    *, rho: float, velocity: float, length: float, mu: float | None = None, nu: float | None = None
) -> dict[str, Any]:
    rho = _pos(rho, "rho")
    velocity = _pos(velocity, "velocity")
    length = _pos(length, "length")
    if mu is not None and nu is not None:
        raise ValueError("specify either mu or nu, not both")
    if mu is not None:
        mu = _pos(mu, "mu")
        nu = mu / rho
    elif nu is not None:
        nu = _pos(nu, "nu")
        mu = nu * rho
    else:
        raise ValueError("either mu (Pa*s) or nu (m^2/s) is required")

    re_num = velocity * length / nu
    q_dyn = 0.5 * rho * velocity * velocity
    regime = "laminar-range" if re_num < 2300.0 else ("transitional-range" if re_num < 1e5 else "turbulent-range")
    return {
        "schema_version": 1,
        "calculation": "reynolds",
        "inputs": {"rho_kg_m3": rho, "velocity_m_s": velocity, "length_m": length, "mu_pa_s": mu, "nu_m2_s": nu},
        "outputs": {
            "Re": re_num,
            "dynamic_pressure_pa": q_dyn,
            "regime_hint": regime,
        },
        "formula": "Re = rho * U * L / mu = U * L / nu; q = 0.5 * rho * U^2",
    }


def calc_yplus(
    *,
    rho: float,
    velocity: float,
    length: float,
    mu: float,
    target_yplus: float,
    growth_rate: float = 1.2,
    layers: int = 15,
    correlation: str = "flat-plate",
) -> dict[str, Any]:
    rho = _pos(rho, "rho")
    velocity = _pos(velocity, "velocity")
    length = _pos(length, "length")
    mu = _pos(mu, "mu")
    target_yplus = _pos(target_yplus, "target_yplus")
    growth_rate = _pos(growth_rate, "growth_rate")
    if layers < 1:
        raise ValueError("layers must be >= 1")

    re_num = rho * velocity * length / mu
    if correlation == "flat-plate":
        # Schlichting turbulent flat-plate skin friction estimate
        cf = (2.0 * math.log10(re_num) - 0.65) ** -2.3 if re_num > 10.0 else 0.058 * (re_num ** -0.2)
        basis = "Schlichting flat-plate Cf = (2*log10(Re) - 0.65)^(-2.3); delta_y1 = 2 * y+ * mu / (rho * u_tau)"
    elif correlation == "pipe":
        # Blasius smooth-pipe friction factor f = 0.3164 * Re^-0.25, Cf = f / 4
        cf = 0.0791 * (re_num ** -0.25)
        basis = "Blasius smooth-pipe Cf = 0.0791 * Re^(-0.25); delta_y1 = 2 * y+ * mu / (rho * u_tau)"
    else:
        raise ValueError(f"unsupported correlation {correlation!r}; choose 'flat-plate' or 'pipe'")

    tau_w = 0.5 * cf * rho * velocity * velocity
    u_tau = math.sqrt(tau_w / rho)
    centroid_y = target_yplus * mu / (rho * u_tau)
    first_cell_height = 2.0 * centroid_y
    if abs(growth_rate - 1.0) < 1e-12:
        total_bl = first_cell_height * layers
    else:
        total_bl = first_cell_height * (growth_rate**layers - 1.0) / (growth_rate - 1.0)

    return {
        "schema_version": 1,
        "calculation": "yplus",
        "correlation": correlation,
        "inputs": {
            "rho_kg_m3": rho,
            "velocity_m_s": velocity,
            "length_m": length,
            "mu_pa_s": mu,
            "target_yplus": target_yplus,
            "growth_rate": growth_rate,
            "layers": layers,
        },
        "outputs": {
            "Re": re_num,
            "Cf": cf,
            "tau_w_pa": tau_w,
            "u_tau_m_s": u_tau,
            "first_layer_centroid_m": centroid_y,
            "first_cell_height_m": first_cell_height,
            "total_bl_thickness_m": total_bl,
        },
        "formula": basis,
    }


def calc_inlet_turbulence(
    *,
    velocity: float,
    hydraulic_diameter: float,
    rho: float,
    mu: float,
    intensity_pct: float | None = None,
    viscosity_ratio: float | None = None,
    length_scale_factor: float = 0.07,
) -> dict[str, Any]:
    velocity = _pos(velocity, "velocity")
    hydraulic_diameter = _pos(hydraulic_diameter, "hydraulic_diameter")
    rho = _pos(rho, "rho")
    mu = _pos(mu, "mu")
    length_scale_factor = _pos(length_scale_factor, "length_scale_factor")

    re_dh = rho * velocity * hydraulic_diameter / mu
    if intensity_pct is None:
        intensity = 0.16 * (re_dh ** (-0.125))
        intensity_source = "fully-developed-pipe-correlation: I = 0.16 * Re_Dh^(-1/8)"
    else:
        intensity = _pos(intensity_pct, "intensity_pct") / 100.0
        intensity_source = "user-specified"

    k = 1.5 * (velocity * intensity) ** 2
    if viscosity_ratio is not None:
        ratio = _pos(viscosity_ratio, "viscosity_ratio")
        mu_t = ratio * mu
        epsilon = rho * CMU * (k * k) / mu_t
        omega = rho * k / mu_t
        length_scale = (CMU ** 0.75) * (k ** 1.5) / epsilon
        closure_source = "intensity-and-viscosity-ratio"
    else:
        length_scale = length_scale_factor * hydraulic_diameter
        epsilon = (CMU ** 0.75) * (k ** 1.5) / length_scale
        omega = math.sqrt(k) / ((CMU ** 0.25) * length_scale)
        mu_t = rho * CMU * (k * k) / epsilon
        ratio = mu_t / mu
        closure_source = f"intensity-and-length-scale (l = {length_scale_factor} * D_h)"

    return {
        "schema_version": 1,
        "calculation": "inlet-turbulence",
        "inputs": {
            "velocity_m_s": velocity,
            "hydraulic_diameter_m": hydraulic_diameter,
            "rho_kg_m3": rho,
            "mu_pa_s": mu,
            "intensity_source": intensity_source,
            "closure_source": closure_source,
        },
        "outputs": {
            "Re_Dh": re_dh,
            "intensity_pct": intensity * 100.0,
            "length_scale_m": length_scale,
            "k_m2_s2": k,
            "epsilon_m2_s3": epsilon,
            "omega_1_s": omega,
            "mu_t_ratio": ratio,
        },
        "formula": "k = 3/2*(U*I)^2; eps = Cmu^(3/4)*k^(3/2)/l; omega = sqrt(k)/(Cmu^(1/4)*l); Cmu = 0.09",
    }


def calc_aero_coeffs(
    *,
    rho: float,
    velocity: float,
    area: float,
    lift: float | None = None,
    drag: float | None = None,
    p_static: float | None = None,
    p_ref: float | None = None,
) -> dict[str, Any]:
    rho = _pos(rho, "rho")
    velocity = _pos(velocity, "velocity")
    area = _pos(area, "area")
    q_dyn = 0.5 * rho * velocity * velocity
    out: dict[str, Any] = {"dynamic_pressure_pa": q_dyn}
    if lift is not None:
        out["Cl"] = _finite(lift, "lift") / (q_dyn * area)
    if drag is not None:
        out["Cd"] = _finite(drag, "drag") / (q_dyn * area)
    if p_static is not None and p_ref is not None:
        out["Cp"] = (_finite(p_static, "p_static") - _finite(p_ref, "p_ref")) / q_dyn
    return {
        "schema_version": 1,
        "calculation": "aero-coeffs",
        "inputs": {
            "rho_kg_m3": rho,
            "velocity_m_s": velocity,
            "area_m2": area,
            "lift_n": lift,
            "drag_n": drag,
            "p_static_pa": p_static,
            "p_ref_pa": p_ref,
        },
        "outputs": out,
        "formula": "q = 0.5*rho*U^2; Cl = L/(q*A); Cd = D/(q*A); Cp = (p - p_ref)/q",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deterministic CFD physics pre-calculator.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_re = sub.add_parser("reynolds")
    p_re.add_argument("--rho", type=float, required=True)
    p_re.add_argument("--velocity", type=float, required=True)
    p_re.add_argument("--length", type=float, required=True)
    p_re.add_argument("--mu", type=float, default=None)
    p_re.add_argument("--nu", type=float, default=None)

    p_yp = sub.add_parser("yplus")
    p_yp.add_argument("--rho", type=float, required=True)
    p_yp.add_argument("--velocity", type=float, required=True)
    p_yp.add_argument("--length", type=float, required=True)
    p_yp.add_argument("--mu", type=float, required=True)
    p_yp.add_argument("--target-yplus", type=float, required=True)
    p_yp.add_argument("--growth-rate", type=float, default=1.2)
    p_yp.add_argument("--layers", type=int, default=15)
    p_yp.add_argument("--correlation", choices=("flat-plate", "pipe"), default="flat-plate")

    p_it = sub.add_parser("inlet-turbulence")
    p_it.add_argument("--velocity", type=float, required=True)
    p_it.add_argument("--hydraulic-diameter", type=float, required=True)
    p_it.add_argument("--rho", type=float, required=True)
    p_it.add_argument("--mu", type=float, required=True)
    p_it.add_argument("--intensity-pct", type=float, default=None)
    p_it.add_argument("--viscosity-ratio", type=float, default=None)
    p_it.add_argument("--length-scale-factor", type=float, default=0.07)

    p_ac = sub.add_parser("aero-coeffs")
    p_ac.add_argument("--rho", type=float, required=True)
    p_ac.add_argument("--velocity", type=float, required=True)
    p_ac.add_argument("--area", type=float, required=True)
    p_ac.add_argument("--lift", type=float, default=None)
    p_ac.add_argument("--drag", type=float, default=None)
    p_ac.add_argument("--p-static", type=float, default=None)
    p_ac.add_argument("--p-ref", type=float, default=None)

    args = parser.parse_args(argv)
    try:
        if args.cmd == "reynolds":
            result = calc_reynolds(rho=args.rho, velocity=args.velocity, length=args.length, mu=args.mu, nu=args.nu)
        elif args.cmd == "yplus":
            result = calc_yplus(
                rho=args.rho,
                velocity=args.velocity,
                length=args.length,
                mu=args.mu,
                target_yplus=args.target_yplus,
                growth_rate=args.growth_rate,
                layers=args.layers,
                correlation=args.correlation,
            )
        elif args.cmd == "inlet-turbulence":
            result = calc_inlet_turbulence(
                velocity=args.velocity,
                hydraulic_diameter=args.hydraulic_diameter,
                rho=args.rho,
                mu=args.mu,
                intensity_pct=args.intensity_pct,
                viscosity_ratio=args.viscosity_ratio,
                length_scale_factor=args.length_scale_factor,
            )
        else:
            result = calc_aero_coeffs(
                rho=args.rho,
                velocity=args.velocity,
                area=args.area,
                lift=args.lift,
                drag=args.drag,
                p_static=args.p_static,
                p_ref=args.p_ref,
            )
    except ValueError as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

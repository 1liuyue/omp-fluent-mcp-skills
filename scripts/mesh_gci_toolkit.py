"""Offline near-wall y+ boundary-layer planner and ASME V&V 20 GCI calculator (Phase B).

Pure standard-library + math/numpy CLI with zero Fluent license requirement:
- ``plan-bl``: computes first-cell height, prism-layer count, total thickness, and
  optional refinement factor against an observed y* range (e.g., stack-baseline).
- ``compute-gci``: implements ASME V&V 20 / Celik et al. (2008) 3-grid Richardson
  extrapolation and Grid Convergence Index (GCI), enforcing r >= 1.3 checks and
  honest oscillatory/divergent/near-zero handling.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any


def plan_boundary_layer(
    *,
    velocity_m_s: float,
    density_kg_m3: float,
    viscosity_pa_s: float,
    length_m: float,
    target_yplus: float,
    growth_rate: float = 1.2,
    n_layers: int | None = None,
    flow_type: str = "internal-pipe",
    observed_ystar_range: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Compute first-cell height (cell-center y+ convention) and prism-layer stack."""
    for name, val in (
        ("velocity_m_s", velocity_m_s),
        ("density_kg_m3", density_kg_m3),
        ("viscosity_pa_s", viscosity_pa_s),
        ("length_m", length_m),
        ("target_yplus", target_yplus),
        ("growth_rate", growth_rate),
    ):
        if not math.isfinite(val) or val <= 0:
            raise ValueError(f"{name} must be positive and finite")
    if growth_rate <= 1.0 or growth_rate > 1.5:
        raise ValueError("growth_rate must be in (1.0, 1.5] (recommended <= 1.2)")

    re = density_kg_m3 * velocity_m_s * length_m / viscosity_pa_s
    if flow_type == "internal-pipe":
        # Petukhov / Haaland smooth pipe friction factor f, Cf = f / 4
        f_darcy = (0.790 * math.log(max(re, 3000.0)) - 1.64) ** -2
        cf = f_darcy / 4.0
        delta99_m = 0.5 * length_m  # fully developed pipe radius upper bound
        cf_formula = "Petukhov smooth pipe Cf = (0.79 ln(Re) - 1.64)^-2 / 4"
    else:
        # Schlichting turbulent flat-plate skin friction
        cf = (2.0 * math.log10(max(re, 1e4)) - 0.65) ** -2.3
        delta99_m = 0.37 * length_m / (re ** 0.2)
        cf_formula = "Schlichting flat-plate Cf = (2 log10(Re) - 0.65)^-2.3"

    tau_w = 0.5 * cf * density_kg_m3 * velocity_m_s ** 2
    u_tau = math.sqrt(tau_w / density_kg_m3)
    # Cell-center distance y_p = y+ * mu / (rho * u_tau); first cell height dy1 = 2 * y_p
    y_center_m = target_yplus * viscosity_pa_s / (density_kg_m3 * u_tau)
    dy1_m = 2.0 * y_center_m

    if target_yplus <= 5.0:
        regime = "wall-resolved (y+ <= 1 recommended for SST/SA)"
        default_layers = 20
    elif target_yplus < 30.0:
        regime = "WARNING: buffer-layer (5 < y+ < 30) — avoid for standard wall functions"
        default_layers = 12
    elif target_yplus <= 300.0:
        regime = "log-law wall-function (30 <= y+ <= 300)"
        default_layers = 10
    else:
        regime = "WARNING: above typical log-law upper bound (y+ > 300)"
        default_layers = 8

    layers = int(n_layers) if n_layers is not None else default_layers
    if layers < 1:
        raise ValueError("n_layers must be >= 1")
    total_height_m = dy1_m * (growth_rate ** layers - 1.0) / (growth_rate - 1.0)
    last_layer_m = dy1_m * (growth_rate ** (layers - 1))

    warnings: list[str] = []
    if 5.0 < target_yplus < 30.0:
        warnings.append("target_yplus falls inside buffer layer (5 < y+ < 30)")
    if target_yplus > 300.0:
        warnings.append("target_yplus exceeds standard log-law ceiling (300)")
    if growth_rate > 1.25:
        warnings.append("growth_rate exceeds NASA TMR recommended upper bound (1.25)")

    obs_guidance = None
    if observed_ystar_range is not None:
        omin, omax = float(observed_ystar_range[0]), float(observed_ystar_range[1])
        obs_guidance = {
            "observed_ystar_min": omin,
            "observed_ystar_max": omax,
            "scale_factor_for_max_to_target": target_yplus / omax if omax > 0 else None,
            "predicted_min_after_uniform_scaling": omin * (target_yplus / omax) if omax > 0 else None,
            "note": (
                "Uniformly shrinking dy1 to bring max y* down to target may push min y* below 30; "
                "use local BOI/zone refinement on high-y* regions rather than uniform global shrinking."
            ),
        }

    return {
        "schema_version": 1,
        "tool": "mesh_gci_toolkit.plan_boundary_layer",
        "inputs": {
            "velocity_m_s": velocity_m_s,
            "density_kg_m3": density_kg_m3,
            "viscosity_pa_s": viscosity_pa_s,
            "length_m": length_m,
            "target_yplus": target_yplus,
            "growth_rate": growth_rate,
            "n_layers": layers,
            "flow_type": flow_type,
        },
        "reynolds_number": re,
        "cf_formula": cf_formula,
        "cf": cf,
        "tau_w_pa": tau_w,
        "u_tau_m_s": u_tau,
        "y_center_m": y_center_m,
        "first_cell_height_m": dy1_m,
        "first_cell_height_mm": dy1_m * 1000.0,
        "last_layer_height_m": last_layer_m,
        "total_prism_thickness_m": total_height_m,
        "estimated_delta99_m": delta99_m,
        "thickness_to_delta99_ratio": total_height_m / delta99_m,
        "regime": regime,
        "warnings": warnings,
        "observed_ystar_guidance": obs_guidance,
    }


def compute_gci(
    *,
    phi: tuple[float, float, float],
    n_cells: tuple[int, int, int] | None = None,
    h: tuple[float, float, float] | None = None,
    dim: int = 3,
    fs: float = 1.25,
    near_zero_phi: float = 1e-9,
    units: str = "",
) -> dict[str, Any]:
    """ASME V&V 20 / Celik et al. (2008) 3-grid GCI calculation.

    Ordering convention: index 0 = fine (1), index 1 = medium (2), index 2 = coarse (3),
    so ``h1 < h2 < h3`` (or ``N1 > N2 > N3``).
    """
    if len(phi) != 3 or not all(math.isfinite(v) for v in phi):
        raise ValueError("phi must contain 3 finite values (fine, medium, coarse)")
    if dim not in (2, 3):
        raise ValueError("dim must be 2 or 3")
    if (n_cells is None) == (h is None):
        raise ValueError("provide exactly one of n_cells or h")

    if n_cells is not None:
        n1, n2, n3 = (int(v) for v in n_cells)
        if not (n1 > n2 > n3 > 0):
            raise ValueError("n_cells must satisfy N_fine > N_medium > N_coarse > 0")
        h1, h2, h3 = (1.0 / n1) ** (1.0 / dim), (1.0 / n2) ** (1.0 / dim), (1.0 / n3) ** (1.0 / dim)
    else:
        assert h is not None
        h1, h2, h3 = (float(v) for v in h)
        if not (0 < h1 < h2 < h3):
            raise ValueError("h must satisfy 0 < h_fine < h_medium < h_coarse")

    r21 = h2 / h1
    r32 = h3 / h2
    warnings: list[str] = []
    if r21 < 1.3:
        warnings.append(f"r21={r21:.4f} < 1.3 (ASME V&V 20 recommends r >= 1.3)")
    if r32 < 1.3:
        warnings.append(f"r32={r32:.4f} < 1.3 (ASME V&V 20 recommends r >= 1.3)")

    phi1, phi2, phi3 = (float(v) for v in phi)
    e32 = phi3 - phi2
    e21 = phi2 - phi1

    base: dict[str, Any] = {
        "schema_version": 1,
        "tool": "mesh_gci_toolkit.compute_gci",
        "units": units,
        "dim": dim,
        "fs": fs,
        "phi_fine_medium_coarse": [phi1, phi2, phi3],
        "r21": r21,
        "r32": r32,
        "e21": e21,
        "e32": e32,
        "warnings": warnings,
    }

    if abs(e21) <= 1e-15 or abs(e32) <= 1e-15:
        base.update(
            {
                "convergence_type": "zero_difference",
                "status": "UNKNOWN",
                "observed_order_p": None,
                "phi_ext_21": phi1,
                "gci_fine_21_pct": 0.0 if abs(e21) <= 1e-15 else None,
                "reason": "e21 or e32 is zero; cannot estimate observed order p",
            }
        )
        return base

    ratio_r = e21 / e32
    s = 1.0 if (e32 / e21) > 0 else -1.0
    if 0.0 < ratio_r < 1.0:
        conv_type = "monotonic_convergence"
    elif -1.0 < ratio_r < 0.0:
        conv_type = "oscillatory_convergence"
        warnings.append("oscillatory convergence detected (-1 < e21/e32 < 0); interpret GCI with caution")
    else:
        conv_type = "divergent"
        base.update(
            {
                "convergence_type": conv_type,
                "convergence_ratio_R": ratio_r,
                "status": "FAIL",
                "observed_order_p": None,
                "phi_ext_21": None,
                "gci_fine_21_pct": None,
                "reason": "|e21/e32| >= 1; solution is not converging with grid refinement",
            }
        )
        return base

    # Fixed-point iteration for observed order p (Celik et al., 2008 Eq. 5)
    p = abs(math.log(abs(e32 / e21))) / math.log(r21)
    p = max(0.05, min(p, 10.0))
    converged_p = False
    for _ in range(200):
        num = (r21 ** p) - s
        den = (r32 ** p) - s
        if num <= 0 or den <= 0:
            break
        q = math.log(num / den)
        p_new = (1.0 / math.log(r21)) * abs(math.log(abs(e32 / e21)) + q)
        if abs(p_new - p) < 1e-10:
            p = p_new
            converged_p = True
            break
        p = 0.5 * p + 0.5 * p_new

    if not converged_p or not math.isfinite(p) or p <= 0:
        base.update(
            {
                "convergence_type": conv_type,
                "convergence_ratio_R": ratio_r,
                "status": "UNKNOWN",
                "observed_order_p": None,
                "reason": "fixed-point iteration for observed order p did not converge",
            }
        )
        return base

    phi_ext_21 = ((r21 ** p) * phi1 - phi2) / ((r21 ** p) - 1.0)
    if abs(phi1) <= near_zero_phi:
        ea21 = None
        gci_fine_21_pct = None
        ea32 = None
        gci_med_32_pct = None
        asymptotic_ratio = None
        warnings.append("abs(phi_fine) <= near_zero_phi; relative GCI omitted (report absolute band)")
    else:
        ea21 = abs((phi1 - phi2) / phi1)
        gci_fine_21_pct = 100.0 * fs * ea21 / ((r21 ** p) - 1.0)
        ea32 = abs((phi2 - phi3) / phi2) if abs(phi2) > near_zero_phi else None
        gci_med_32_pct = (100.0 * fs * ea32 / ((r32 ** p) - 1.0)) if ea32 is not None else None
        asymptotic_ratio = (
            (gci_med_32_pct / ((r21 ** p) * gci_fine_21_pct))
            if (gci_med_32_pct is not None and gci_fine_21_pct and gci_fine_21_pct > 0)
            else None
        )

    abs_band_21 = fs * abs(phi1 - phi2) / ((r21 ** p) - 1.0)
    base.update(
        {
            "convergence_type": conv_type,
            "convergence_ratio_R": ratio_r,
            "status": "PASS" if (conv_type == "monotonic_convergence" and not any("< 1.3" in w for w in warnings)) else "WARN",
            "observed_order_p": p,
            "phi_ext_21": phi_ext_21,
            "e_a_21": ea21,
            "gci_fine_21_pct": gci_fine_21_pct,
            "gci_fine_21_abs": abs_band_21,
            "gci_medium_32_pct": gci_med_32_pct,
            "asymptotic_ratio": asymptotic_ratio,
        }
    )
    return base


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_bl = sub.add_parser("plan-bl", help="Plan near-wall first cell height and prism layers")
    p_bl.add_argument("--velocity", type=float, required=True)
    p_bl.add_argument("--density", type=float, default=1.16)
    p_bl.add_argument("--viscosity", type=float, default=1.72e-5)
    p_bl.add_argument("--length", type=float, required=True)
    p_bl.add_argument("--target-yplus", type=float, required=True)
    p_bl.add_argument("--growth-rate", type=float, default=1.2)
    p_bl.add_argument("--n-layers", type=int, default=None)
    p_bl.add_argument("--flow-type", choices=("internal-pipe", "flat-plate"), default="internal-pipe")
    p_bl.add_argument("--observed-ystar", type=float, nargs=2, default=None)

    p_gci = sub.add_parser("compute-gci", help="Compute ASME V&V 20 3-grid GCI")
    p_gci.add_argument("--phi", type=float, nargs=3, required=True, help="fine medium coarse values")
    p_gci.add_argument("--n-cells", type=int, nargs=3, default=None, help="fine medium coarse cell counts")
    p_gci.add_argument("--h", type=float, nargs=3, default=None, help="fine medium coarse grid sizes")
    p_gci.add_argument("--dim", type=int, choices=(2, 3), default=3)
    p_gci.add_argument("--units", default="")

    args = parser.parse_args()
    if args.cmd == "plan-bl":
        res = plan_boundary_layer(
            velocity_m_s=args.velocity,
            density_kg_m3=args.density,
            viscosity_pa_s=args.viscosity,
            length_m=args.length,
            target_yplus=args.target_yplus,
            growth_rate=args.growth_rate,
            n_layers=args.n_layers,
            flow_type=args.flow_type,
            observed_ystar_range=tuple(args.observed_ystar) if args.observed_ystar else None,
        )
    else:
        res = compute_gci(
            phi=tuple(args.phi),
            n_cells=tuple(args.n_cells) if args.n_cells else None,
            h=tuple(args.h) if args.h else None,
            dim=args.dim,
            units=args.units,
        )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

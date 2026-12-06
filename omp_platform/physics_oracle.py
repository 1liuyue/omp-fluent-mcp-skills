"""Order-of-Magnitude Physics Sanity Oracle for CFD pre/post-solve verification.

Cross-checks simulated quantities against analytical/empirical correlations
(Reynolds regime, Darcy-Weisbach/Haaland friction drop, mass conservation,
and near-wall y+ parity). Mechanical verdicts cap at EVIDENCE-COMPLETE, never PASS.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class OracleCheck:
    name: str
    status: str  # EVIDENCE-COMPLETE | WARN | FAIL | UNKNOWN
    measured: Any
    reference: Any
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def haaland_friction_factor(re: float, rel_roughness: float = 0.0) -> float:
    """Explicit Haaland approximation to Colebrook-White Darcy friction factor."""
    if re <= 0.0 or not math.isfinite(re):
        raise ValueError("Reynolds number must be positive and finite")
    if re < 2300.0:
        return 64.0 / re
    term = (rel_roughness / 3.7) ** 1.11 + 6.9 / re
    inv_sqrt_f = -1.8 * math.log10(term)
    return 1.0 / (inv_sqrt_f * inv_sqrt_f)


def check_reynolds_and_regime(
    *, rho: float, velocity: float, diameter: float, mu: float, declared_model: str = ""
) -> OracleCheck:
    if any(not math.isfinite(v) or v <= 0.0 for v in (rho, velocity, diameter, mu)):
        return OracleCheck("reynolds_regime", "FAIL", None, None, "rho, velocity, diameter, mu must be positive finite")
    re = rho * velocity * diameter / mu
    regime = "laminar" if re < 2300.0 else ("transitional" if re < 4000.0 else "turbulent")
    model_l = declared_model.lower()
    if regime == "turbulent" and "laminar" in model_l:
        return OracleCheck(
            "reynolds_regime", "FAIL", round(re, 1), regime,
            f"Re={re:.2e} is turbulent but declared_model={declared_model!r} is laminar",
        )
    if regime == "laminar" and any(k in model_l for k in ("k-epsilon", "ske", "rke", "rsm", "wall_fn")):
        return OracleCheck(
            "reynolds_regime", "WARN", round(re, 1), regime,
            f"Re={re:.2e} is laminar but high-Re turbulence model {declared_model!r} is declared",
        )
    return OracleCheck("reynolds_regime", "EVIDENCE-COMPLETE", round(re, 1), regime, f"Re={re:.2e} ({regime}) consistent")


def check_continuity(*, inflow_kg_s: float | None, outflow_kg_s: float | None, tol_rel: float = 1e-3) -> OracleCheck:
    if inflow_kg_s is None or outflow_kg_s is None or inflow_kg_s <= 0.0 or outflow_kg_s <= 0.0:
        return OracleCheck("continuity", "UNKNOWN", None, tol_rel, "requires positive inflow and outflow (single-sided cannot pass)")
    rel = abs(inflow_kg_s - outflow_kg_s) / max(inflow_kg_s, outflow_kg_s)
    status = "EVIDENCE-COMPLETE" if rel <= tol_rel else "FAIL"
    return OracleCheck("continuity", status, round(rel, 6), tol_rel, f"relative mass imbalance = {rel:.3e} (tol={tol_rel:.1e})")


def check_pressure_drop_order(
    *,
    rho: float,
    velocity: float,
    diameter: float,
    length: float,
    mu: float,
    simulated_dp_pa: float,
    roughness_m: float = 0.0,
    factor_low: float = 0.25,
    factor_high: float = 15.0,
) -> OracleCheck:
    """Compare simulated pressure drop against straight-duct Darcy-Weisbach baseline."""
    if not math.isfinite(simulated_dp_pa):
        return OracleCheck("pressure_drop_order", "FAIL", simulated_dp_pa, None, "simulated_dp_pa is not finite")
    if simulated_dp_pa <= 0.0:
        return OracleCheck("pressure_drop_order", "FAIL", simulated_dp_pa, "> 0", "non-positive pressure drop violates passive flow direction")
    re = rho * velocity * diameter / mu
    f_d = haaland_friction_factor(re, roughness_m / diameter)
    dp_ref = f_d * (length / diameter) * 0.5 * rho * velocity * velocity
    ratio = simulated_dp_pa / max(dp_ref, 1e-30)
    if ratio < factor_low or ratio > factor_high:
        return OracleCheck(
            "pressure_drop_order", "WARN", round(simulated_dp_pa, 3), round(dp_ref, 3),
            f"simulated Δp={simulated_dp_pa:.2f} Pa is {ratio:.2f}x straight-duct ref {dp_ref:.2f} Pa (outside [{factor_low}, {factor_high}]x)",
        )
    return OracleCheck(
        "pressure_drop_order", "EVIDENCE-COMPLETE", round(simulated_dp_pa, 3), round(dp_ref, 3),
        f"simulated Δp={simulated_dp_pa:.2f} Pa ({ratio:.2f}x straight-duct ref {dp_ref:.2f} Pa)",
    )


def check_yplus_model_parity(
    *, yplus_mean: float, yplus_max: float, wall_treatment: str
) -> OracleCheck:
    wt = wall_treatment.lower()
    if any(k in wt for k in ("standard", "scalable", "non-equilibrium", "wall_fn")):
        if yplus_mean < 30.0 or yplus_max > 300.0:
            return OracleCheck(
                "yplus_parity", "WARN", {"mean": yplus_mean, "max": yplus_max}, "[30, 300]",
                f"wall-function y+ (mean={yplus_mean:.1f}, max={yplus_max:.1f}) outside log-law band [30, 300]",
            )
        return OracleCheck("yplus_parity", "EVIDENCE-COMPLETE", {"mean": yplus_mean, "max": yplus_max}, "[30, 300]", "wall-function y+ within [30, 300]")
    if any(k in wt for k in ("enhanced", "resolved", "sst", "omega", "low-re")):
        if yplus_mean > 5.0:
            return OracleCheck(
                "yplus_parity", "WARN", {"mean": yplus_mean, "max": yplus_max}, "<= 1 (mean <= 5)",
                f"near-wall resolved model has high y+ mean={yplus_mean:.1f} (target ~1)",
            )
        return OracleCheck("yplus_parity", "EVIDENCE-COMPLETE", {"mean": yplus_mean, "max": yplus_max}, "<= 5", "resolved near-wall y+ acceptable")
    return OracleCheck("yplus_parity", "UNKNOWN", {"mean": yplus_mean, "max": yplus_max}, None, f"unrecognized wall_treatment={wall_treatment!r}")


def run_oracle(spec: dict[str, Any]) -> dict[str, Any]:
    """Run all applicable sanity checks from a structured case summary dict."""
    checks: list[OracleCheck] = []
    if all(k in spec for k in ("rho", "velocity", "diameter", "mu")):
        checks.append(
            check_reynolds_and_regime(
                rho=float(spec["rho"]),
                velocity=float(spec["velocity"]),
                diameter=float(spec["diameter"]),
                mu=float(spec["mu"]),
                declared_model=str(spec.get("turbulence_model") or ""),
            )
        )
        if "length" in spec and "simulated_dp_pa" in spec:
            checks.append(
                check_pressure_drop_order(
                    rho=float(spec["rho"]),
                    velocity=float(spec["velocity"]),
                    diameter=float(spec["diameter"]),
                    length=float(spec["length"]),
                    mu=float(spec["mu"]),
                    simulated_dp_pa=float(spec["simulated_dp_pa"]),
                    roughness_m=float(spec.get("roughness_m", 0.0)),
                )
            )
    if "inflow_kg_s" in spec or "outflow_kg_s" in spec:
        checks.append(
            check_continuity(
                inflow_kg_s=spec.get("inflow_kg_s"),
                outflow_kg_s=spec.get("outflow_kg_s"),
                tol_rel=float(spec.get("continuity_tol_rel", 1e-3)),
            )
        )
    if all(k in spec for k in ("yplus_mean", "yplus_max", "wall_treatment")):
        checks.append(
            check_yplus_model_parity(
                yplus_mean=float(spec["yplus_mean"]),
                yplus_max=float(spec["yplus_max"]),
                wall_treatment=str(spec["wall_treatment"]),
            )
        )
    statuses = {c.status for c in checks}
    if not checks:
        overall = "UNKNOWN"
    elif "FAIL" in statuses:
        overall = "FAIL"
    elif "WARN" in statuses or "UNKNOWN" in statuses:
        overall = "WARN"
    else:
        overall = "EVIDENCE-COMPLETE"
    return {
        "tool": "physics_oracle",
        "status": overall,
        "checks": [c.to_dict() for c in checks],
    }

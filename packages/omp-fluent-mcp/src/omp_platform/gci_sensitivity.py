"""L4a ASME V&V 20 / Celik (2008) Grid Convergence Index (GCI) & Sensitivity Analysis.

Computes apparent order p, Richardson extrapolated value, GCI_fine_21, GCI_32,
and asymptotic range ratio from a 3-grid refinement study (Fine > Medium > Coarse),
plus OAT parameter sensitivity ranking for L0 Class-C assumptions.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from omp_platform.evidence_io import RunArtifactStore, resolve_run_dir
from omp_platform.l4a_artifacts import build_l4a_receipt, commit_l4a_receipt

_GCI_FILENAME = "l4a_gci.json"
_SENSITIVITY_FILENAME = "l4a_sensitivity.json"
_GCI_KIND = "l4a_gci"
_SENSITIVITY_KIND = "l4a_sensitivity"
_PRODUCER = "gci_sensitivity"


def _confidence(level: str, limitations: list[str]) -> dict[str, Any]:
    return {"level": level, "limitations": limitations}


def _sensitivity_evidence_link(run_dir: str | Path, parameters: set[str]) -> dict[str, Any]:
    """Describe the evidence link carried by the committed receipt.

    The frozen run contract is read but never rewritten: the backfill is a
    versioned part of the sensitivity receipt, so a re-run commits a new Result
    Version instead of mutating run.json.input_provenance.
    """
    link: dict[str, Any] = {
        "locator": f"derived/{_SENSITIVITY_FILENAME}",
        "parameters": sorted(parameters),
        "backfilled_parameters": [],
    }
    base = resolve_run_dir(run_dir)
    run_path = RunArtifactStore(base).path_for("run.json")
    if not run_path.is_file():
        return link
    target = run_path.resolve()
    if target.parent not in {base, base / ".evidence"}:
        raise ValueError(f"run.json must remain directly inside run_dir: {target}")
    with target.open("r", encoding="utf-8") as handle:
        run_data = json.load(handle)
    provenance = run_data.get("input_provenance") if isinstance(run_data, dict) else None
    if not isinstance(provenance, list):
        return link
    backfilled = []
    for entry in provenance:
        if not isinstance(entry, dict):
            continue
        parameter = entry.get("parameter")
        if not isinstance(parameter, str) or parameter not in parameters:
            continue
        evidence = entry.get("sensitivity_evidence")
        if evidence is None or (isinstance(evidence, str) and not evidence.strip()):
            backfilled.append(parameter)
    link["backfilled_parameters"] = sorted(backfilled)
    return link


def _deliver_gci(
    result: dict[str, Any],
    run_dir: str | Path | None,
    *,
    n_fine: float,
    n_medium: float,
    n_coarse: float,
    max_gci_fine_pct: float,
) -> dict[str, Any]:
    """Adapt the pure GCI result and commit one receipt when a run is supplied."""
    metric_keys = (
        "r21",
        "r32",
        "apparent_order_p",
        "phi_ext_21",
        "e_a_21_pct",
        "e_ext_21_pct",
        "gci_fine_21_pct",
        "gci_32_pct",
        "asymptotic_ratio",
        "max_gci_fine_pct_threshold",
    )
    status = result.get("status")
    receipt = build_l4a_receipt(
        result,
        kind=_GCI_KIND,
        producer=_PRODUCER,
        metrics={key: result[key] for key in metric_keys if key in result},
        thresholds={"max_gci_fine_pct": max_gci_fine_pct},
        warnings=result.get("warnings"),
        sensitivity=result.get("sensitivity"),
        rollback={
            "required": status == "FAIL",
            "target": "L0" if status == "FAIL" else None,
        },
        provenance={
            "sources": ["run.json"] if run_dir is not None else [],
            "grid_counts": {"fine": n_fine, "medium": n_medium, "coarse": n_coarse},
        },
    )
    if run_dir is not None:
        return commit_l4a_receipt(receipt, run_dir, _GCI_FILENAME, sources=("run.json",))
    return receipt


def solve_celik_order_p(
    e21: float,
    e32: float,
    r21: float,
    r32: float,
    *,
    tol: float = 1e-10,
    max_iter: int = 200,
) -> tuple[float, bool]:
    """Fixed-point solver for Celik et al. (2008) Eq. (5) apparent order p."""
    ratio = e32 / e21
    s = 1.0 if ratio > 0 else -1.0
    p = max(0.05, min(abs(math.log(abs(ratio))) / math.log(r21), 10.0))
    for _ in range(max_iter):
        numer_q = (r21 ** p) - s
        denom_q = (r32 ** p) - s
        if denom_q <= 0 or numer_q <= 0:
            return p, False
        q = math.log(numer_q / denom_q)
        p_new = abs(math.log(abs(ratio)) + q) / math.log(r21)
        if not math.isfinite(p_new) or p_new <= 0:
            return p, False
        if abs(p_new - p) < tol:
            return p_new, True
        p = 0.5 * p + 0.5 * p_new
    return p, False


def compute_gci(
    *,
    n_fine: float,
    n_medium: float,
    n_coarse: float,
    phi_fine: float,
    phi_medium: float,
    phi_coarse: float,
    dim: int = 3,
    safety_factor: float = 1.25,
    max_gci_fine_pct: float = 2.0,
    run_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compute 3-grid Roache/Celik (2008) GCI metrics."""
    for name, val in (
        ("n_fine", n_fine),
        ("n_medium", n_medium),
        ("n_coarse", n_coarse),
        ("phi_fine", phi_fine),
        ("phi_medium", phi_medium),
        ("phi_coarse", phi_coarse),
        ("safety_factor", safety_factor),
        ("max_gci_fine_pct", max_gci_fine_pct),
    ):
        if not math.isfinite(float(val)):
            raise ValueError(f"{name} must be finite, got {val!r}")
    if not (n_fine > n_medium > n_coarse > 0):
        raise ValueError("Grid cell counts must satisfy n_fine > n_medium > n_coarse > 0")
    if dim not in (2, 3):
        raise ValueError("dim must be 2 or 3")

    r21 = (n_fine / n_medium) ** (1.0 / dim)
    r32 = (n_medium / n_coarse) ** (1.0 / dim)

    e21 = phi_medium - phi_fine
    e32 = phi_coarse - phi_medium

    warnings: list[str] = []
    if r21 < 1.3 or r32 < 1.3:
        warnings.append(f"Refinement ratio r21={r21:.3f}, r32={r32:.3f} (< 1.3 ASME recommendation).")

    def _result(
        *,
        status: str,
        conv_type: str,
        p_val: float | None = None,
        phi_ext: float | None = None,
        ea21: float | None = None,
        eext21: float | None = None,
        gci21: float | None = None,
        gci32: float | None = None,
        asymp: float | None = None,
        extra_warnings: list[str] | None = None,
        confidence_level: str = "MEDIUM",
        limitations: list[str] | None = None,
        sensitivity: dict[str, Any] | None = None,
        sensitivity_only: bool = False,
    ) -> dict[str, Any]:
        result = {
            "status": status,
            "convergence_type": conv_type,
            "r21": round(r21, 4),
            "r32": round(r32, 4),
            "apparent_order_p": round(p_val, 4) if p_val is not None else None,
            "phi_ext_21": round(phi_ext, 6) if phi_ext is not None else None,
            "e_a_21_pct": round(ea21, 4) if ea21 is not None else None,
            "e_ext_21_pct": round(eext21, 4) if eext21 is not None else None,
            "gci_fine_21_pct": round(gci21, 4) if gci21 is not None else None,
            "gci_32_pct": round(gci32, 4) if gci32 is not None else None,
            "asymptotic_ratio": round(asymp, 4) if asymp is not None else None,
            "max_gci_fine_pct_threshold": max_gci_fine_pct,
            "warnings": warnings + (extra_warnings or []),
            "confidence": _confidence(confidence_level, limitations or []),
            "sensitivity": sensitivity,
            "sensitivity_only": sensitivity_only,
        }
        return _deliver_gci(
            result,
            run_dir,
            n_fine=n_fine,
            n_medium=n_medium,
            n_coarse=n_coarse,
            max_gci_fine_pct=max_gci_fine_pct,
        )

    if abs(e21) < 1e-15 and abs(e32) < 1e-15:
        return _result(
            status="EVIDENCE-COMPLETE",
            conv_type="exact_match",
            phi_ext=phi_fine,
            ea21=0.0,
            eext21=0.0,
            gci21=0.0,
            gci32=0.0,
            asymp=1.0,
            confidence_level="MEDIUM",
            limitations=["Apparent order is not defined for exact grid equality; zero GCI is reported."],
        )
    if abs(e32) < 1e-15:
        return _result(
            status="FAIL",
            conv_type="non_asymptotic_jump",
            ea21=abs(e21 / max(abs(phi_fine), 1e-30)) * 100.0,
            extra_warnings=["Coarse and medium grids are identical (e32=0) while fine grid jumped (e21!=0)."],
            confidence_level="INSUFFICIENT",
            limitations=["A zero coarse-to-medium difference with a nonzero fine-to-medium jump is non-asymptotic."],
        )
    if abs(e21) < 1e-15:
        return _result(
            status="WARN",
            conv_type="fine_medium_identical",
            phi_ext=phi_fine,
            ea21=0.0,
            eext21=0.0,
            gci21=0.0,
            extra_warnings=["Fine and medium grids are identical (e21=0); apparent order p is undefined."],
            confidence_level="LOW",
            limitations=["Apparent order is undefined when the fine and medium values are identical."],
        )

    ratio = e32 / e21
    s = 1.0 if ratio > 0 else -1.0
    # General non-uniform monotonic convergence requires e32/e21 > ln(r32)/ln(r21)
    div_bound = math.log(r32) / math.log(r21)
    if s > 0 and ratio <= div_bound:
        return _result(
            status="FAIL",
            conv_type="monotonic_divergence",
            ea21=abs(e21 / max(abs(phi_fine), 1e-30)) * 100.0,
            extra_warnings=[
                f"Monotonic grid divergence detected (e32/e21={ratio:.4f} <= ln(r32)/ln(r21)={div_bound:.4f}); GCI is invalid."
            ],
            confidence_level="INSUFFICIENT",
            limitations=["Monotonic grid divergence invalidates Richardson extrapolation and GCI."],
        )
    conv_type = "monotonic" if s > 0 else "oscillatory"
    if s < 0:
        warnings.append("Oscillatory grid convergence detected (e32/e21 < 0); interpret GCI cautiously.")

    # Fixed-point iteration for Celik (2008) Eq. (5)
    p, converged_fp = solve_celik_order_p(e21, e32, r21, r32, tol=1e-9)

    if not converged_fp:
        warnings.append("Fixed-point iteration for apparent order p did not strictly converge; check grid monotonicity.")

    r21_p = r21 ** p
    r32_p = r32 ** p
    phi_ext_21 = (r21_p * phi_fine - phi_medium) / (r21_p - 1.0)
    e_a_21 = abs((phi_fine - phi_medium) / max(abs(phi_fine), 1e-30))
    e_ext_21 = abs((phi_ext_21 - phi_fine) / max(abs(phi_ext_21), 1e-30))
    gci_fine_21 = (safety_factor * e_a_21) / max(r21_p - 1.0, 1e-12)

    e_a_32 = abs((phi_medium - phi_coarse) / max(abs(phi_medium), 1e-30))
    gci_32 = (safety_factor * e_a_32) / max(r32_p - 1.0, 1e-12)
    asymp_ratio = gci_32 / max(r21_p * gci_fine_21, 1e-15)

    gci_fine_pct = gci_fine_21 * 100.0
    gci_32_pct = gci_32 * 100.0

    if not converged_fp or not (1.0 - 1e-9 <= p <= 2.0 + 1e-9):
        reason = (
            "Fixed-point iteration did not converge."
            if not converged_fp
            else f"Apparent order p={p:.4f} is outside the admissible 1-2 range."
        )
        warnings.append(reason + " Results are retained for sensitivity analysis only.")
        return _result(
            status="WARN",
            conv_type=conv_type,
            p_val=None,
            ea21=e_a_21 * 100.0,
            confidence_level="LOW",
            limitations=[reason],
            sensitivity={
                "raw_apparent_order_p": round(p, 6),
                "raw_gci_fine_21_pct": round(gci_fine_pct, 6),
                "raw_gci_32_pct": round(gci_32_pct, 6),
            },
            sensitivity_only=True,
        )

    if gci_fine_pct <= max_gci_fine_pct and s > 0:
        status = "EVIDENCE-COMPLETE"
        confidence_level = "HIGH" if not warnings else "MEDIUM"
        limitations = [] if not warnings else list(warnings)
    elif gci_fine_pct <= max_gci_fine_pct * 2.0:
        status = "WARN"
        confidence_level = "LOW"
        limitations = ["Fine-grid GCI exceeds the primary threshold but remains below the warning limit."]
    else:
        status = "FAIL"
        confidence_level = "INSUFFICIENT"
        limitations = ["Fine-grid GCI exceeds the warning limit."]
    if s < 0:
        confidence_level = "LOW" if status != "FAIL" else "INSUFFICIENT"
        limitations = [*limitations, "Oscillatory convergence limits asymptotic-ratio interpretation."]

    return _result(
        status=status,
        conv_type=conv_type,
        p_val=p,
        phi_ext=phi_ext_21,
        ea21=e_a_21 * 100.0,
        eext21=e_ext_21 * 100.0,
        gci21=gci_fine_pct,
        gci32=gci_32_pct,
        asymp=asymp_ratio,
        confidence_level=confidence_level,
        limitations=limitations,
    )


def rank_sensitivity(
    *,
    baseline_value: float,
    perturbations: list[dict[str, Any]],
    flip_threshold_pct: float = 5.0,
    run_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Rank one-at-a-time (OAT) parameter sensitivity perturbations.

    Each item in perturbations: {"parameter": str, "tier": "A"|"B"|"C", "low_value": float, "high_value": float}
    (or single "perturbed_value": float).
    """
    if not perturbations:
        raise ValueError("perturbations must be non-empty")
    if not (math.isfinite(float(baseline_value)) and math.isfinite(float(flip_threshold_pct))):
        raise ValueError("baseline_value and flip_threshold_pct must be finite")
    denom = max(abs(baseline_value), 1e-12)
    ranked: list[dict[str, Any]] = []
    for item in perturbations:
        param = str(item["parameter"])
        tier = str(item.get("tier", "C"))
        if "low_value" in item and "high_value" in item:
            lo = float(item["low_value"])
            hi = float(item["high_value"])
            if not (math.isfinite(lo) and math.isfinite(hi)):
                raise ValueError(f"Non-finite perturbation value for {param!r}")
            swing = abs(hi - lo)
            max_dev = max(abs(lo - baseline_value), abs(hi - baseline_value))
        else:
            pv = float(item["perturbed_value"])
            if not math.isfinite(pv):
                raise ValueError(f"Non-finite perturbed_value for {param!r}")
            swing = abs(pv - baseline_value)
            max_dev = swing
        swing_pct = (swing / denom) * 100.0
        max_dev_pct = (max_dev / denom) * 100.0
        ranked.append(
            {
                "parameter": param,
                "tier": tier,
                "swing_abs": round(swing, 6),
                "swing_pct": round(swing_pct, 3),
                "max_dev_pct": round(max_dev_pct, 3),
                "exceeds_threshold": max_dev_pct > flip_threshold_pct,
            }
        )
    ranked.sort(key=lambda r: r["max_dev_pct"], reverse=True)
    dominant_c = [r["parameter"] for r in ranked if r["tier"] == "C" and r["exceeds_threshold"]]
    status = "WARN" if dominant_c else "EVIDENCE-COMPLETE"
    result = {
        "status": status,
        "baseline_value": baseline_value,
        "flip_threshold_pct": flip_threshold_pct,
        "dominant_class_c_parameters": dominant_c,
        "ranking": ranked,
    }
    if dominant_c:
        result["rollback_target"] = "L0"
        result["rollback_reason"] = (
            f"Class-C dominant parameters exceed the {flip_threshold_pct}% flip threshold: "
            f"{', '.join(dominant_c)}; re-validate L0 assumptions before delivery."
        )
    parameters = {str(item["parameter"]) for item in ranked}
    provenance: dict[str, Any] = {}
    if run_dir is not None:
        provenance = {
            "sources": ["run.json"],
            "sensitivity_evidence": _sensitivity_evidence_link(run_dir, parameters),
        }
    receipt = build_l4a_receipt(
        result,
        kind=_SENSITIVITY_KIND,
        producer=_PRODUCER,
        metrics={
            "baseline_value": baseline_value,
            "flip_threshold_pct": flip_threshold_pct,
            "ranking": ranked,
            "dominant_class_c_parameters": dominant_c,
        },
        thresholds={"flip_threshold_pct": flip_threshold_pct},
        sensitivity={
            "ranked_parameters": sorted(parameters),
            "dominant_class_c_parameters": dominant_c,
        },
        rollback={"required": bool(dominant_c), "target": "L0" if dominant_c else None},
        provenance=provenance,
    )
    if run_dir is not None:
        return commit_l4a_receipt(
            receipt, run_dir, _SENSITIVITY_FILENAME, sources=("run.json",)
        )
    return receipt

"""L4a Field-vs-CFD Reality Validation Tool.

Aligns measured experimental/DCS CSV data with CFD CSV profiles (by ID or 1D
coordinate linear interpolation), computes MAE, RMSE, systematic Bias, MAPE%,
max relative error, R^2, and optionally renders a 2-panel validation figure.
"""
from __future__ import annotations

import csv
import json
import math
import subprocess
import sys
from pathlib import Path
from typing import Any

from omp_platform.l4a_artifacts import build_l4a_receipt, commit_l4a_receipt

_FIELD_FILENAME = "l4a_field_validation.json"
_FIELD_KIND = "l4a_field_validation"
_FIELD_PRODUCER = "field_validation"


def _read_csv_rows(path: str | Path) -> list[dict[str, str]]:
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"CSV file not found: {src}")
    with src.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _interp1d(xs: list[float], ys: list[float], x_target: float) -> float:
    if not xs:
        raise ValueError("Empty CFD coordinate series")
    pairs = sorted(zip(xs, ys), key=lambda p: p[0])
    if x_target <= pairs[0][0]:
        return pairs[0][1]
    if x_target >= pairs[-1][0]:
        return pairs[-1][1]
    for (x0, y0), (x1, y1) in zip(pairs, pairs[1:]):
        if x0 <= x_target <= x1:
            if abs(x1 - x0) < 1e-15:
                return 0.5 * (y0 + y1)
            t = (x_target - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return pairs[-1][1]


def _render_validation_plot(
    *,
    plot_path: str | Path,
    xs: list[float],
    m_vals: list[float],
    c_vals: list[float],
    coord_col: str | None,
    measured_col: str,
    units: str,
    max_mape_pct: float,
    mape_pct: float,
    r2: float | None,
) -> str:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    dst = Path(plot_path).expanduser().resolve()
    dst.parent.mkdir(parents=True, exist_ok=True)
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 4.2), dpi=200)
    ax1.plot(xs, m_vals, "o-", color="#1d4ed8", label="Measured", linewidth=1.8)
    ax1.plot(xs, c_vals, "s--", color="#dc2626", label="CFD", linewidth=1.8)
    ax1.set_xlabel(coord_col or "Point Index")
    ax1.set_ylabel(f"{measured_col} ({units})" if units else measured_col)
    ax1.set_title("Profile Comparison (Measured vs CFD)")
    ax1.grid(True, alpha=0.3)
    ax1.legend()

    lo = min(min(m_vals), min(c_vals))
    hi = max(max(m_vals), max(c_vals))
    pad = max((hi - lo) * 0.08, 1e-6)
    ax2.plot([lo - pad, hi + pad], [lo - pad, hi + pad], "k-", lw=1.0, label="1:1 Parity")
    ax2.plot([lo - pad, hi + pad], [(lo - pad) * (1 + max_mape_pct / 100), (hi + pad) * (1 + max_mape_pct / 100)], "k--", lw=0.8, alpha=0.5, label=f"±{max_mape_pct:.0f}% band")
    ax2.plot([lo - pad, hi + pad], [(lo - pad) * (1 - max_mape_pct / 100), (hi + pad) * (1 - max_mape_pct / 100)], "k--", lw=0.8, alpha=0.5)
    ax2.scatter(m_vals, c_vals, color="#0f766e", zorder=5)
    ax2.set_xlabel(f"Measured ({units})" if units else "Measured")
    ax2.set_ylabel(f"CFD ({units})" if units else "CFD")
    r2_label = f"{r2:.3f}" if r2 is not None else "not reported"
    ax2.set_title(f"Parity Plot (MAPE={mape_pct:.2f}%, R2={r2_label})")
    ax2.grid(True, alpha=0.3)
    ax2.legend()
    fig.tight_layout()
    fig.savefig(dst, dpi=200)
    plt.close(fig)
    return str(dst)


def render_validation_plot_isolated(payload: dict[str, Any]) -> str:
    """Render validation PNG in a child Python process so matplotlib stays out of MCP."""
    proc = subprocess.run(
        [sys.executable, "-m", "omp_platform.field_validation", "--render-plot-stdin"],
        input=json.dumps(payload),
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


def validate_field_vs_cfd(
    *,
    measured_csv: str | Path,
    cfd_csv: str | Path,
    measured_col: str,
    cfd_col: str | None = None,
    coord_col: str | None = None,
    id_col: str | None = None,
    units: str = "",
    max_mape_pct: float = 10.0,
    warn_mape_pct: float = 20.0,
    max_loa_pct: float | None = None,
    plot_path: str | Path | None = None,
    isolate_plot_process: bool = False,
    run_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compare measured vs CFD values and return statistical error metrics + verdict."""
    m_rows = _read_csv_rows(measured_csv)
    c_rows = _read_csv_rows(cfd_csv)
    if not m_rows or not c_rows:
        raise ValueError("measured_csv and cfd_csv must both be non-empty")
    if not (math.isfinite(float(max_mape_pct)) and math.isfinite(float(warn_mape_pct))):
        raise ValueError("max_mape_pct and warn_mape_pct must be finite")
    if max_loa_pct is not None and not math.isfinite(float(max_loa_pct)):
        raise ValueError("max_loa_pct must be finite when provided")

    c_col = cfd_col or measured_col
    aligned: list[dict[str, Any]] = []
    out_of_bounds_points: list[dict[str, Any]] = []
    warnings: list[str] = []

    if id_col:
        c_map = {r[id_col].strip(): float(r[c_col]) for r in c_rows if id_col in r and c_col in r}
        for idx, r in enumerate(m_rows):
            key = r[id_col].strip()
            if key not in c_map:
                continue
            aligned.append({"label": key, "coord": float(idx), "measured": float(r[measured_col]), "cfd": c_map[key]})
    elif coord_col:
        c_xs = [float(r[coord_col]) for r in c_rows]
        c_ys = [float(r[c_col]) for r in c_rows]
        c_min, c_max = min(c_xs), max(c_xs)
        for idx, r in enumerate(m_rows):
            x = float(r[coord_col])
            y_m = float(r[measured_col])
            clamped = x < c_min or x > c_max
            y_c = _interp1d(c_xs, c_ys, x)
            pt_label = f"pt_{idx+1}"
            aligned.append({"label": pt_label, "coord": x, "measured": y_m, "cfd": y_c, "extrapolated_clamped": clamped})
            if clamped:
                out_of_bounds_points.append({"label": pt_label, "coord": x, "cfd_range": [c_min, c_max]})
        if out_of_bounds_points:
            warnings.append(
                f"{len(out_of_bounds_points)} measured point(s) fell outside CFD {coord_col} range [{c_min}, {c_max}] and were endpoint-clamped."
            )
    else:
        n = min(len(m_rows), len(c_rows))
        for idx in range(n):
            aligned.append(
                {
                    "label": f"row_{idx+1}",
                    "coord": float(idx),
                    "measured": float(m_rows[idx][measured_col]),
                    "cfd": float(c_rows[idx][c_col]),
                }
            )

    if not aligned:
        raise ValueError("No overlapping points could be aligned between measured_csv and cfd_csv")

    errs: list[float] = []
    abs_errs: list[float] = []
    rel_errs_pct: list[float] = []
    m_vals: list[float] = []
    c_vals: list[float] = []

    for pt in aligned:
        m = pt["measured"]
        c = pt["cfd"]
        if not (math.isfinite(m) and math.isfinite(c)):
            raise ValueError(f"Non-finite value detected at {pt['label']}")
        diff = c - m
        rel_pct = (abs(diff) / max(abs(m), 1e-12)) * 100.0
        pt["diff_cfd_minus_meas"] = round(diff, 6)
        pt["rel_err_pct"] = round(rel_pct, 3)
        errs.append(diff)
        abs_errs.append(abs(diff))
        rel_errs_pct.append(rel_pct)
        m_vals.append(m)
        c_vals.append(c)

    n = len(aligned)
    mae = sum(abs_errs) / n
    rmse = math.sqrt(sum(e * e for e in errs) / n)
    bias = sum(errs) / n
    mape_pct = sum(rel_errs_pct) / n
    max_abs_err = max(abs_errs)
    max_rel_err_pct = max(rel_errs_pct)

    m_mean = sum(m_vals) / n
    ss_tot = sum((m - m_mean) ** 2 for m in m_vals)
    ss_res = sum(e * e for e in errs)
    r2_raw = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-30 else None
    r2 = round(r2_raw, 4) if r2_raw is not None and r2_raw > 0.5 else None
    if r2 is None:
        warnings.append(
            "R² is not reported because measured variance is zero or the coefficient is not above 0.5."
        )

    loa_lower: float | None = None
    loa_upper: float | None = None
    loa_width_pct: float | None = None
    if n >= 2:
        diff_std = math.sqrt(sum((error - bias) ** 2 for error in errs) / (n - 1))
        loa_lower = bias - 1.96 * diff_std
        loa_upper = bias + 1.96 * diff_std
        loa_width_pct = (loa_upper - loa_lower) / max(abs(m_mean), 1e-12) * 100.0

    if loa_width_pct is None or max_loa_pct is None:
        method_agreement = "NOT_EVALUATED"
        agreement_reason = "Bland-Altman agreement requires at least two paired points and an explicit max_loa_pct limit."
    elif loa_width_pct <= max_loa_pct:
        method_agreement = "WITHIN_LIMIT"
        agreement_reason = "Bland-Altman 95% limits-of-agreement width is within the declared limit."
    else:
        method_agreement = "OUTSIDE_LIMIT"
        agreement_reason = "Bland-Altman 95% limits-of-agreement width exceeds the declared limit."
        warnings.append(agreement_reason)

    if mape_pct <= max_mape_pct:
        verdict = "WARN" if out_of_bounds_points else "EVIDENCE-COMPLETE"
    elif mape_pct <= warn_mape_pct:
        verdict = "WARN"
    else:
        verdict = "FAIL"
    if r2 is None and verdict != "FAIL":
        verdict = "WARN"
    if method_agreement == "OUTSIDE_LIMIT" and verdict != "FAIL":
        verdict = "WARN"

    limitations: list[str] = []
    if r2 is None:
        limitations.append("R² is unavailable under the reporting rule.")
    if method_agreement != "WITHIN_LIMIT":
        limitations.append(agreement_reason)
    if out_of_bounds_points:
        limitations.append("Endpoint-clamped points limit profile-agreement claims.")
    if verdict == "FAIL":
        confidence_level = "INSUFFICIENT"
    elif verdict == "WARN":
        confidence_level = "LOW"
    elif r2 is not None and method_agreement == "WITHIN_LIMIT":
        confidence_level = "HIGH"
    else:
        confidence_level = "MEDIUM"

    plot_out: str | None = None
    if plot_path:
        plot_payload = {
            "plot_path": str(Path(plot_path).expanduser().resolve()),
            "xs": [p["coord"] for p in aligned],
            "m_vals": m_vals,
            "c_vals": c_vals,
            "coord_col": coord_col,
            "measured_col": measured_col,
            "units": units,
            "max_mape_pct": max_mape_pct,
            "mape_pct": mape_pct,
            "r2": r2,
        }
        plot_out = render_validation_plot_isolated(plot_payload) if isolate_plot_process else _render_validation_plot(**plot_payload)

    result = {
        "status": verdict,
        "points_compared": n,
        "units": units,
        "metrics": {
            "mae": round(mae, 6),
            "rmse": round(rmse, 6),
            "bias_cfd_minus_meas": round(bias, 6),
            "mape_pct": round(mape_pct, 3),
            "max_abs_err": round(max_abs_err, 6),
            "max_rel_err_pct": round(max_rel_err_pct, 3),
            "r_squared": r2,
            "loa_lower": round(loa_lower, 6) if loa_lower is not None else None,
            "loa_upper": round(loa_upper, 6) if loa_upper is not None else None,
            "loa_width_pct": round(loa_width_pct, 3) if loa_width_pct is not None else None,
        },
        "thresholds": {
            "max_mape_pct": max_mape_pct,
            "warn_mape_pct": warn_mape_pct,
            "max_loa_pct": max_loa_pct,
        },
        "method_agreement": method_agreement,
        "confidence": {"level": confidence_level, "limitations": limitations},
        "out_of_bounds_points": out_of_bounds_points,
        "warnings": warnings,
        "plot_path": plot_out,
        "points": aligned,
    }
    if verdict == "FAIL":
        result["rollback_target"] = "L0"
        result["rollback_reason"] = (
            f"Measured-vs-CFD MAPE {mape_pct:.3f}% exceeds the {warn_mape_pct:.3f}% "
            "acceptance limit; revisit L0 reference data and operating-point assumptions before delivery."
        )
    measured_path = str(Path(measured_csv).expanduser().resolve())
    cfd_path = str(Path(cfd_csv).expanduser().resolve())
    receipt = build_l4a_receipt(
        result,
        kind=_FIELD_KIND,
        producer=_FIELD_PRODUCER,
        metrics=result["metrics"],
        thresholds=result["thresholds"],
        warnings=result["warnings"],
        rollback={
            "required": verdict == "FAIL",
            "target": "L0" if verdict == "FAIL" else None,
        },
        provenance={
            "sources": [measured_path, cfd_path] if run_dir is not None else [],
            "measured_csv": measured_path,
            "cfd_csv": cfd_path,
            "units": units,
        },
    )
    if run_dir is not None:
        return commit_l4a_receipt(
            receipt, run_dir, _FIELD_FILENAME, sources=(measured_path, cfd_path)
        )
    return receipt


if __name__ == "__main__":
    if "--render-plot-stdin" in sys.argv:
        data = json.loads(sys.stdin.read())
        print(_render_validation_plot(**data))

"""L4a Field-vs-CFD Reality Validation Tool.

Aligns measured experimental/DCS CSV data with CFD CSV profiles (by ID or 1D
coordinate linear interpolation), computes MAE, RMSE, systematic Bias, MAPE%,
max relative error, R^2, and optionally renders a 2-panel validation figure.

Alignment, coverage, metrics and verdict are kept as separate stages. Formal
evidence is gated on coverage against an explicit planned point set; implicit
row pairing is preview-only.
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
_DUPLICATE_POLICIES = frozenset({"error", "last", "mean"})


def _read_csv_rows(path: str | Path) -> list[dict[str, str]]:
    src = Path(path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"CSV file not found: {src}")
    with src.open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _interp1d_pairs(pairs: list[tuple[float, float]], x_target: float) -> float:
    if not pairs:
        raise ValueError("Empty CFD coordinate series")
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


def _interp1d(xs: list[float], ys: list[float], x_target: float) -> float:
    pairs = sorted(zip(xs, ys), key=lambda p: p[0])
    return _interp1d_pairs(pairs, x_target)


def _prepare_coord_pairs(
    rows: list[dict[str, str]], coord_col: str, value_col: str
) -> list[tuple[float, float]]:
    """Sort CFD coordinates once and collapse identical duplicates."""
    pairs = sorted((float(row[coord_col]), float(row[value_col])) for row in rows)
    if not pairs:
        raise ValueError("Empty CFD coordinate series")
    deduped: list[tuple[float, float]] = []
    for x, y in pairs:
        if deduped and abs(x - deduped[-1][0]) < 1e-15:
            if abs(y - deduped[-1][1]) > 1e-12:
                raise ValueError(f"Duplicate CFD coordinates with conflicting values at {x}")
            continue
        deduped.append((x, y))
    return deduped


def _parse_id_groups(
    rows: list[dict[str, str]], id_col: str, value_col: str
) -> dict[str, list[float]]:
    groups: dict[str, list[float]] = {}
    for row in rows:
        if id_col in row and value_col in row:
            key = row[id_col].strip()
            groups.setdefault(key, []).append(float(row[value_col]))
    return groups


def _resolve_duplicate_groups(
    groups: dict[str, list[float]], policy: str, side: str
) -> tuple[dict[str, float], dict[str, int]]:
    duplicates = {key: len(vals) for key, vals in groups.items() if len(vals) > 1}
    if duplicates and policy == "error":
        raise ValueError(f"Duplicate IDs in {side} data: {sorted(duplicates)}")
    resolved: dict[str, float] = {}
    for key, vals in groups.items():
        if len(vals) == 1 or policy == "last":
            resolved[key] = vals[-1]
        else:  # mean
            resolved[key] = sum(vals) / len(vals)
    return resolved, duplicates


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
    planned_ids: list[str] | None = None,
    planned_weights: dict[str, float] | None = None,
    min_coverage_pct: float | None = None,
    min_area_coverage_pct: float | None = None,
    duplicate_policy: str = "error",
    abs_tol: float | None = None,
    reference_scale: float | None = None,
    preview: bool = False,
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
    if duplicate_policy not in _DUPLICATE_POLICIES:
        raise ValueError(f"duplicate_policy must be one of {sorted(_DUPLICATE_POLICIES)}")
    if abs_tol is not None and (not math.isfinite(float(abs_tol)) or float(abs_tol) < 0):
        raise ValueError("abs_tol must be finite and >= 0")
    if reference_scale is not None and (
        not math.isfinite(float(reference_scale)) or float(reference_scale) <= 0
    ):
        raise ValueError("reference_scale must be finite and > 0")
    for name, value in (
        ("min_coverage_pct", min_coverage_pct),
        ("min_area_coverage_pct", min_area_coverage_pct),
    ):
        if value is not None and (
            not math.isfinite(float(value)) or not 0.0 <= float(value) <= 100.0
        ):
            raise ValueError(f"{name} must be finite and within [0, 100]")
    planned_plan: list[str] | None = None
    if planned_ids is not None:
        if not isinstance(planned_ids, (list, tuple)) or not planned_ids:
            raise ValueError("planned_ids must be a non-empty list")
        planned_plan = [str(item).strip() for item in planned_ids]
        if any(not item for item in planned_plan):
            raise ValueError("planned_ids must not contain empty ids")
        if len(set(planned_plan)) != len(planned_plan):
            raise ValueError("planned_ids contains duplicate ids")
    if planned_weights is not None:
        if not isinstance(planned_weights, dict) or not planned_weights:
            raise ValueError("planned_weights must be a non-empty mapping")
        total_weights = 0.0
        for weight in planned_weights.values():
            if not math.isfinite(float(weight)) or float(weight) < 0:
                raise ValueError("planned_weights values must be finite and >= 0")
            total_weights += float(weight)
        if total_weights <= 0:
            raise ValueError("planned_weights must sum to a positive value")
    if planned_plan is not None and not id_col:
        raise ValueError("planned_ids requires id_col")
    if planned_weights is not None and not id_col:
        raise ValueError("planned_weights requires id_col")

    c_col = cfd_col or measured_col
    aligned: list[dict[str, Any]] = []
    out_of_bounds_points: list[dict[str, Any]] = []
    missing_in_cfd: list[str] = []
    missing_in_measured: list[str] = []
    duplicate_ids: dict[str, dict[str, int]] = {}
    warnings: list[str] = []
    pairing_mode = "id" if id_col else ("coord" if coord_col else "row_preview")

    if id_col:
        if planned_plan is None:
            planned_plan = list(dict.fromkeys(row[id_col].strip() for row in m_rows))
        m_groups = _parse_id_groups(m_rows, id_col, measured_col)
        c_groups = _parse_id_groups(c_rows, id_col, c_col)
        m_map, m_dups = _resolve_duplicate_groups(m_groups, duplicate_policy, "measured")
        c_map, c_dups = _resolve_duplicate_groups(c_groups, duplicate_policy, "CFD")
        duplicate_ids = {"measured": m_dups, "cfd": c_dups}
        if m_dups or c_dups:
            warnings.append(
                f"Duplicate IDs were resolved with duplicate_policy={duplicate_policy!r}."
            )
        for idx, key in enumerate(planned_plan):
            if key not in m_map:
                missing_in_measured.append(key)
            if key not in c_map:
                missing_in_cfd.append(key)
            if key in m_map and key in c_map:
                aligned.append(
                    {
                        "label": key,
                        "coord": float(idx),
                        "measured": m_map[key],
                        "cfd": c_map[key],
                    }
                )
    elif coord_col:
        pairs = _prepare_coord_pairs(c_rows, coord_col, c_col)
        c_min, c_max = pairs[0][0], pairs[-1][0]
        for idx, row in enumerate(m_rows):
            x = float(row[coord_col])
            y_m = float(row[measured_col])
            clamped = x < c_min or x > c_max
            y_c = _interp1d_pairs(pairs, x)
            pt_label = f"pt_{idx+1}"
            aligned.append(
                {
                    "label": pt_label,
                    "coord": x,
                    "measured": y_m,
                    "cfd": y_c,
                    "extrapolated_clamped": clamped,
                }
            )
            if clamped:
                out_of_bounds_points.append(
                    {"label": pt_label, "coord": x, "cfd_range": [c_min, c_max]}
                )
        planned_plan = [f"pt_{idx+1}" for idx in range(len(m_rows))]
        if out_of_bounds_points:
            warnings.append(
                f"{len(out_of_bounds_points)} measured point(s) fell outside CFD {coord_col} range [{c_min}, {c_max}] and were endpoint-clamped."
            )
    else:
        if not preview:
            raise ValueError(
                "Neither id_col nor coord_col was given; implicit row pairing is "
                "preview-only. Pass id_col/coord_col, or set preview=True to inspect "
                "row-paired subset statistics."
            )
        warnings.append(
            "Row pairing is explicit preview mode (preview=True) and cannot produce formal L4a evidence."
        )
        n_rows = min(len(m_rows), len(c_rows))
        for idx in range(n_rows):
            aligned.append(
                {
                    "label": f"row_{idx+1}",
                    "coord": float(idx),
                    "measured": float(m_rows[idx][measured_col]),
                    "cfd": float(c_rows[idx][c_col]),
                }
            )

    if preview and pairing_mode != "row_preview":
        warnings.append("Preview mode requested; results cannot be formal L4a evidence.")

    if not aligned:
        missing_hint = ""
        if missing_in_cfd or missing_in_measured:
            missing_hint = (
                f" (missing in CFD: {missing_in_cfd}; missing in measured: {missing_in_measured})"
            )
        raise ValueError(
            "No overlapping points could be aligned between measured_csv and cfd_csv" + missing_hint
        )

    # Coverage stage: planned set against aligned points (optionally area-weighted).
    matched_points = len(aligned)
    planned_points = len(planned_plan) if planned_plan is not None else None
    coverage_pct = (
        (matched_points / planned_points) * 100.0 if planned_points else None
    )
    effective_min_coverage = (
        float(min_coverage_pct) if min_coverage_pct is not None else 100.0
    )
    area_coverage_pct: float | None = None
    area_requirement: float | None = None
    if planned_weights is not None:
        if planned_plan is not None and all(key in planned_weights for key in planned_plan):
            total_weight = sum(float(planned_weights[key]) for key in planned_plan)
            matched_labels = {point["label"] for point in aligned}
            if total_weight > 0:
                matched_weight = sum(
                    float(planned_weights[key])
                    for key in planned_plan
                    if key in matched_labels
                )
                area_coverage_pct = (matched_weight / total_weight) * 100.0
                area_requirement = (
                    float(min_area_coverage_pct)
                    if min_area_coverage_pct is not None
                    else effective_min_coverage
                )
        else:
            warnings.append(
                "Area weights do not cover every planned point; only point coverage is reported."
            )

    if pairing_mode == "row_preview":
        coverage_ok = False
        effective_min_coverage_reported: float | None = None
    else:
        effective_min_coverage_reported = effective_min_coverage
        coverage_ok = coverage_pct is not None and (
            coverage_pct + 1e-9 >= effective_min_coverage
        )
        if coverage_pct is not None and not coverage_ok:
            detail = []
            if missing_in_cfd:
                detail.append("missing in CFD: " + ", ".join(missing_in_cfd))
            if missing_in_measured:
                detail.append("missing in measured: " + ", ".join(missing_in_measured))
            suffix = f" ({'; '.join(detail)})" if detail else ""
            warnings.append(
                f"Planned-point coverage {coverage_pct:.1f}% is below the required "
                f"{effective_min_coverage:.1f}%{suffix}."
            )
        if area_coverage_pct is not None and area_requirement is not None and (
            area_coverage_pct + 1e-9 < area_requirement
        ):
            coverage_ok = False
            warnings.append(
                f"Planned-area coverage {area_coverage_pct:.1f}% is below the required "
                f"{area_requirement:.1f}%."
            )

    errs: list[float] = []
    abs_errs: list[float] = []
    rel_errs_pct: list[float] = []
    m_vals: list[float] = []
    c_vals: list[float] = []
    near_zero_abs_errs: list[float] = []

    for pt in aligned:
        m = pt["measured"]
        c = pt["cfd"]
        if not (math.isfinite(m) and math.isfinite(c)):
            raise ValueError(f"Non-finite value detected at {pt['label']}")
        diff = c - m
        near_zero = abs_tol is not None and abs(m) <= float(abs_tol)
        if near_zero:
            rel_pct: float | None = None
            near_zero_abs_errs.append(abs(diff))
            pt["near_zero"] = True
        else:
            denominator_floor = (
                float(reference_scale) if reference_scale is not None else 1e-12
            )
            rel_pct = (abs(diff) / max(abs(m), denominator_floor)) * 100.0
            rel_errs_pct.append(rel_pct)
        pt["diff_cfd_minus_meas"] = round(diff, 6)
        pt["rel_err_pct"] = round(rel_pct, 3) if rel_pct is not None else None
        pt["abs_err"] = round(abs(diff), 6)
        errs.append(diff)
        abs_errs.append(abs(diff))
        m_vals.append(m)
        c_vals.append(c)

    n = len(aligned)
    mae = sum(abs_errs) / n
    rmse = math.sqrt(sum(e * e for e in errs) / n)
    bias = sum(errs) / n
    mape_pct = (sum(rel_errs_pct) / len(rel_errs_pct)) if rel_errs_pct else None
    max_abs_err = max(abs_errs)
    max_rel_err_pct = max(rel_errs_pct) if rel_errs_pct else None
    near_zero_max_abs_err = max(near_zero_abs_errs) if near_zero_abs_errs else None
    near_zero_ok: bool | None = None
    if abs_tol is not None:
        near_zero_ok = (
            near_zero_max_abs_err is None
            or near_zero_max_abs_err <= float(abs_tol)
        )

    m_mean = sum(m_vals) / n
    ss_tot = sum((m - m_mean) ** 2 for m in m_vals)
    ss_res = sum(e * e for e in errs)
    r2_raw = 1.0 - (ss_res / ss_tot) if ss_tot > 1e-30 else None
    r2 = round(r2_raw, 4) if r2_raw is not None and r2_raw > 0.5 else None
    r2_raw_value = round(r2_raw, 4) if r2_raw is not None else None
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

    if mape_pct is None:
        mape_state = "PASS" if near_zero_ok else "FAIL"
    elif mape_pct <= max_mape_pct:
        mape_state = "PASS"
    elif mape_pct <= warn_mape_pct:
        mape_state = "WARN"
    else:
        mape_state = "FAIL"
    if near_zero_ok is False:
        mape_state = "FAIL"

    if mape_state == "PASS":
        verdict = "WARN" if out_of_bounds_points else "EVIDENCE-COMPLETE"
    elif mape_state == "WARN":
        verdict = "WARN"
    else:
        verdict = "FAIL"
    if r2 is None and verdict != "FAIL":
        verdict = "WARN"
    if method_agreement == "OUTSIDE_LIMIT" and verdict != "FAIL":
        verdict = "WARN"
    if preview and verdict != "FAIL":
        verdict = "WARN"
    if pairing_mode != "row_preview" and not coverage_ok and verdict != "FAIL":
        verdict = "WARN"

    limitations: list[str] = []
    if r2 is None:
        limitations.append("R² is unavailable under the reporting rule.")
    if method_agreement != "WITHIN_LIMIT":
        limitations.append(agreement_reason)
    if out_of_bounds_points:
        limitations.append("Endpoint-clamped points limit profile-agreement claims.")
    if abs_tol is not None:
        limitations.append(
            f"Near-zero measured points (|measured| <= abs_tol={abs_tol}) were judged by absolute tolerance."
        )
    if preview or pairing_mode == "row_preview":
        limitations.append("Preview alignment limits formal profile-agreement claims.")
    if pairing_mode != "row_preview" and not coverage_ok and coverage_pct is not None:
        limitations.append(
            f"Planned-point coverage {coverage_pct:.1f}% is below the required {effective_min_coverage:.1f}%."
        )
    if (
        area_coverage_pct is not None
        and area_requirement is not None
        and area_coverage_pct + 1e-9 < area_requirement
    ):
        limitations.append(
            f"Planned-area coverage {area_coverage_pct:.1f}% is below the required {area_requirement:.1f}%."
        )
    if verdict == "FAIL":
        confidence_level = "INSUFFICIENT"
    elif verdict == "WARN":
        confidence_level = "LOW"
    elif r2 is not None and method_agreement == "WITHIN_LIMIT":
        confidence_level = "HIGH"
    else:
        confidence_level = "MEDIUM"

    coverage = {
        "pairing_mode": pairing_mode,
        "planned_points": planned_points,
        "matched_points": matched_points,
        "coverage_pct": round(coverage_pct, 3) if coverage_pct is not None else None,
        "area_coverage_pct": round(area_coverage_pct, 3) if area_coverage_pct is not None else None,
        "min_coverage_pct": (
            round(effective_min_coverage_reported, 3)
            if effective_min_coverage_reported is not None
            else None
        ),
        "min_area_coverage_pct": (
            round(area_requirement, 3) if area_requirement is not None else None
        ),
        "meets_requirement": coverage_ok,
        "missing_in_cfd": missing_in_cfd,
        "missing_in_measured": missing_in_measured,
        "duplicate_ids": duplicate_ids,
    }

    thresholds: dict[str, Any] = {
        "max_mape_pct": max_mape_pct,
        "warn_mape_pct": warn_mape_pct,
        "max_loa_pct": max_loa_pct,
    }
    if min_coverage_pct is not None:
        thresholds["min_coverage_pct"] = min_coverage_pct
    if min_area_coverage_pct is not None:
        thresholds["min_area_coverage_pct"] = min_area_coverage_pct
    if abs_tol is not None:
        thresholds["abs_tol"] = abs_tol
    if reference_scale is not None:
        thresholds["reference_scale"] = reference_scale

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
            "mape_pct": mape_pct if mape_pct is not None else 0.0,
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
            "mape_pct": round(mape_pct, 3) if mape_pct is not None else None,
            "max_abs_err": round(max_abs_err, 6),
            "max_rel_err_pct": round(max_rel_err_pct, 3) if max_rel_err_pct is not None else None,
            "r_squared": r2,
            "r_squared_raw": r2_raw_value,
            "loa_lower": round(loa_lower, 6) if loa_lower is not None else None,
            "loa_upper": round(loa_upper, 6) if loa_upper is not None else None,
            "loa_width_pct": round(loa_width_pct, 3) if loa_width_pct is not None else None,
            "near_zero_points": len(near_zero_abs_errs),
            "near_zero_max_abs_err": (
                round(near_zero_max_abs_err, 6)
                if near_zero_max_abs_err is not None
                else None
            ),
            "near_zero_ok": near_zero_ok,
        },
        "thresholds": thresholds,
        "coverage": coverage,
        "preview": bool(preview),
        "method_agreement": method_agreement,
        "confidence": {"level": confidence_level, "limitations": limitations},
        "out_of_bounds_points": out_of_bounds_points,
        "warnings": warnings,
        "plot_path": plot_out,
        "points": aligned,
    }
    if verdict == "FAIL":
        result["rollback_target"] = "L0"
        if mape_pct is not None:
            result["rollback_reason"] = (
                f"Measured-vs-CFD MAPE {mape_pct:.3f}% exceeds the {warn_mape_pct:.3f}% "
                "acceptance limit; revisit L0 reference data and operating-point assumptions before delivery."
            )
        else:
            result["rollback_reason"] = (
                f"Near-zero absolute error {near_zero_max_abs_err} exceeds abs_tol {abs_tol}; "
                "revisit L0 reference data and operating-point assumptions before delivery."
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
            "coverage": coverage,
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

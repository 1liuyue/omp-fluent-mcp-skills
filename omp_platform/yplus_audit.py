"""L4a Area-Weighted Wall y+ Distribution Auditor.

Computes area-weighted wall y+ band fractions across physical boundary-layer
regions ([0,1], (1,30), [30,300], >300), weighted percentiles, and wall-treatment
compatibility verdicts from CSV exports or numeric arrays.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any

from omp_platform.l4a_artifacts import write_l4a_artifact


def _weighted_quantile(values: list[float], weights: list[float], q: float) -> float:
    pairs = sorted(zip(values, weights), key=lambda p: p[0])
    total_w = sum(w for _, w in pairs)
    if total_w <= 0:
        return pairs[0][0]
    target = q * total_w
    acc = 0.0
    for val, w in pairs:
        acc += w
        if acc >= target:
            return val
    return pairs[-1][0]


def audit_yplus_arrays(
    yplus_values: list[float],
    *,
    face_areas: list[float] | None = None,
    coordinates: list[list[float]] | None = None,
    wall_treatment: str = "wall_function",
    zone_name: str = "all_walls",
    run_dir: str | Path | None = None,
) -> dict[str, Any]:
    if not yplus_values:
        raise ValueError("yplus_values must be non-empty")
    if face_areas is not None and len(face_areas) != len(yplus_values):
        raise ValueError("face_areas length must match yplus_values length")
    if coordinates is not None and len(coordinates) != len(yplus_values):
        raise ValueError("coordinates length must match yplus_values length")

    areas = list(face_areas) if face_areas is not None else [1.0] * len(yplus_values)
    clean_y: list[float] = []
    clean_a: list[float] = []
    clean_idx: list[int] = []
    non_finite = 0
    for idx, (y, a) in enumerate(zip(yplus_values, areas)):
        if not (math.isfinite(y) and math.isfinite(a)) or a < 0 or y < 0:
            non_finite += 1
            continue
        clean_y.append(float(y))
        clean_a.append(float(a))
        clean_idx.append(idx)

    if non_finite > 0 or not clean_y:
        result = {
            "zone": zone_name,
            "wall_treatment": wall_treatment,
            "status": "FAIL",
            "reason": f"Detected {non_finite} invalid/non-finite/negative y+ or area entries.",
            "confidence": {
                "level": "INSUFFICIENT",
                "limitations": ["Invalid or non-finite wall samples prevent a distribution audit."],
            },
        }
        if run_dir is not None:
            write_derived_json(run_dir, "l4a_yplus_audit.json", result)
        return result

    total_area = sum(clean_a)
    if total_area <= 0.0:
        raise ValueError("Total wall area must be positive")

    w_mean = sum(y * a for y, a in zip(clean_y, clean_a)) / total_area
    b_visc = sum(a for y, a in zip(clean_y, clean_a) if y <= 1.0) / total_area * 100.0
    b_1_5 = sum(a for y, a in zip(clean_y, clean_a) if 1.0 < y <= 5.0) / total_area * 100.0
    b_5_30 = sum(a for y, a in zip(clean_y, clean_a) if 5.0 < y < 30.0) / total_area * 100.0
    b_log = sum(a for y, a in zip(clean_y, clean_a) if 30.0 <= y <= 300.0) / total_area * 100.0
    b_over = sum(a for y, a in zip(clean_y, clean_a) if y > 300.0) / total_area * 100.0
    b_res5 = b_visc + b_1_5
    b_buf = b_1_5 + b_5_30

    wt = wall_treatment.lower()
    reasons: list[str] = []
    if "sst_auto" in wt or "yplus_insensitive" in wt:
        # Ansys k-omega SST automatic y+-insensitive wall treatment:
        # viscous sublayer [0,1] and log-law [30,300] are both valid; buffer (1,30) and >300 are penalized.
        effective = b_visc + b_log
        if effective >= 80.0 and b_over <= 10.0:
            status = "EVIDENCE-COMPLETE"
        elif effective >= 60.0:
            status = "WARN"
            reasons.append(
                f"SST auto-wall valid coverage ([0,1]+[30,300]) is {effective:.1f}% (< 80%) or >300 is {b_over:.1f}% (> 10%)."
            )
        else:
            status = "FAIL"
            reasons.append(
                f"SST auto-wall valid coverage is only {effective:.1f}% (< 60%); buffer={b_buf:.1f}%, >300={b_over:.1f}%."
            )
    elif any(k in wt for k in ("wall_fn", "wall_function", "standard", "scalable", "non-equilibrium")):
        if b_log >= 80.0 and b_buf <= 15.0:
            status = "EVIDENCE-COMPLETE"
        elif b_log >= 60.0:
            status = "WARN"
            reasons.append(f"Log-law band [30,300] covers {b_log:.1f}% (< 80%) or buffer (1,30) is {b_buf:.1f}% (> 15%).")
        else:
            status = "FAIL"
            reasons.append(f"Log-law band [30,300] covers only {b_log:.1f}% (< 60%); buffer={b_buf:.1f}%, >300={b_over:.1f}%.")
    elif any(k in wt for k in ("resolved", "enhanced", "sst", "omega", "low_re", "low-re")):
        if b_res5 >= 90.0 and w_mean <= 2.0:
            status = "EVIDENCE-COMPLETE"
        elif b_res5 >= 75.0:
            status = "WARN"
            reasons.append(f"Resolved near-wall band (y+<=5) is {b_res5:.1f}%, area-weighted mean={w_mean:.2f}.")
        else:
            status = "FAIL"
            reasons.append(f"Near-wall mesh too coarse for resolved treatment: y+<=5 covers only {b_res5:.1f}%, mean={w_mean:.2f}.")
    else:
        status = "UNKNOWN"
        reasons.append(f"Unrecognized wall_treatment={wall_treatment!r}; distribution computed without target rule.")

    max_pos = max(range(len(clean_y)), key=lambda i: clean_y[i])
    orig_max_idx = clean_idx[max_pos]
    max_location: dict[str, Any] = {
        "face_index": orig_max_idx,
        "yplus_max": round(clean_y[max_pos], 4),
        "coords": [round(float(c), 6) for c in coordinates[orig_max_idx]] if coordinates is not None else None,
    }

    result = {
        "zone": zone_name,
        "wall_treatment": wall_treatment,
        "face_count": len(clean_y),
        "area_weighted": face_areas is not None,
        "total_area": round(total_area, 6),
        "max_location": max_location,
        "stats": {
            "min": round(min(clean_y), 4),
            "p50": round(_weighted_quantile(clean_y, clean_a, 0.50), 4),
            "mean": round(w_mean, 4),
            "p95": round(_weighted_quantile(clean_y, clean_a, 0.95), 4),
            "p99": round(_weighted_quantile(clean_y, clean_a, 0.99), 4),
            "max": round(max(clean_y), 4),
        },
        "area_fraction_pct": {
            "viscous_le_1": round(b_visc, 2),
            "near_wall_1_to_5": round(b_1_5, 2),
            "buffer_5_to_30": round(b_5_30, 2),
            "log_law_30_to_300": round(b_log, 2),
            "coarse_gt_300": round(b_over, 2),
        },
        "compatibility_metrics": {
            "resolved_le_5": round(b_res5, 2),
            "buffer_1_to_30": round(b_buf, 2),
            "sst_auto_valid_coverage": round(b_visc + b_log, 2),
        },
        "confidence": {
            "level": (
                "HIGH"
                if status == "EVIDENCE-COMPLETE" and face_areas is not None
                else "MEDIUM"
                if status == "EVIDENCE-COMPLETE"
                else "LOW"
                if status == "WARN"
                else "INSUFFICIENT"
            ),
            "limitations": (
                []
                if face_areas is not None
                else ["Face areas were not supplied; band fractions are unweighted."]
            ),
        },
        "status": status,
        "reasons": reasons,
    }
    if run_dir is not None:
        write_l4a_artifact(run_dir, "l4a_yplus_audit.json", result)
    return result


def audit_yplus_csv(
    csv_path: str | Path,
    *,
    yplus_col: str = "yplus",
    area_col: str | None = None,
    coord_cols: list[str] | None = None,
    wall_treatment: str = "wall_function",
    zone_name: str | None = None,
    run_dir: str | Path | None = None,
) -> dict[str, Any]:
    src = Path(csv_path).expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"y+ CSV not found: {src}")
    y_vals: list[float] = []
    areas: list[float] | None = [] if area_col else None
    coords: list[list[float]] | None = [] if coord_cols else None
    with src.open("r", encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle):
            y_vals.append(float(row[yplus_col]))
            if areas is not None and area_col is not None:
                areas.append(float(row[area_col]))
            if coords is not None and coord_cols is not None:
                coords.append([float(row[c]) for c in coord_cols])
    return audit_yplus_arrays(
        y_vals,
        face_areas=areas,
        coordinates=coords,
        wall_treatment=wall_treatment,
        zone_name=zone_name or src.stem,
        run_dir=run_dir,
    )

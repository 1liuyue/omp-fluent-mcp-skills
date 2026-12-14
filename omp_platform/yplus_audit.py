"""L4a Area-Weighted Wall y+ Distribution Auditor.

Computes area-weighted wall y+ band fractions across physical boundary-layer
regions ([0,1], (1,30), [30,300], >300), weighted percentiles, and wall-treatment
compatibility verdicts from CSV exports or numeric arrays.

The computation is pure. :func:`yplus_receipt` adapts a computed result to the
unified L4a evidence receipt; the public entry points commit that same receipt
through the versioned Store whenever a run directory is supplied.
"""
from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any

from omp_platform.l4a_artifacts import build_l4a_receipt, commit_l4a_receipt
from omp_platform.verdicts import EVIDENCE_COMPLETE, FAIL, UNKNOWN

_YPLUS_FILENAME = "l4a_yplus_audit.json"
_YPLUS_KIND = "l4a_yplus_audit"
_YPLUS_PRODUCER = "yplus_audit"

_WALL_FN_THRESHOLDS = {
    "rule": "wall_function",
    "log_law_valid_pct": 80.0,
    "log_law_warn_pct": 60.0,
    "buffer_max_pct": 15.0,
}
_SST_AUTO_THRESHOLDS = {
    "rule": "sst_auto",
    "valid_coverage_pct": 80.0,
    "warn_coverage_pct": 60.0,
    "coarse_max_pct": 10.0,
}
_RESOLVED_THRESHOLDS = {
    "rule": "resolved",
    "resolved_le_5_pct": 90.0,
    "resolved_warn_pct": 75.0,
    "mean_max": 2.0,
}
_UNKNOWN_THRESHOLDS = {"rule": "unrecognized"}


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


def _thresholds_for(wall_treatment: str) -> dict[str, Any]:
    wt = wall_treatment.lower()
    if "sst_auto" in wt or "yplus_insensitive" in wt:
        return dict(_SST_AUTO_THRESHOLDS)
    if any(k in wt for k in ("wall_fn", "wall_function", "standard", "scalable", "non-equilibrium")):
        return dict(_WALL_FN_THRESHOLDS)
    if any(k in wt for k in ("resolved", "enhanced", "sst", "omega", "low_re", "low-re")):
        return dict(_RESOLVED_THRESHOLDS)
    return dict(_UNKNOWN_THRESHOLDS)


def _compute_yplus(
    yplus_values: list[float],
    *,
    face_areas: list[float] | None = None,
    coordinates: list[list[float]] | None = None,
    wall_treatment: str = "wall_function",
    zone_name: str = "all_walls",
) -> dict[str, Any]:
    """Pure computation: return the domain result with no envelope or I/O."""
    if not yplus_values:
        raise ValueError("yplus_values must be non-empty")
    if face_areas is not None and len(face_areas) != len(yplus_values):
        raise ValueError("face_areas length must match yplus_values length")
    if coordinates is not None and len(coordinates) != len(yplus_values):
        raise ValueError("coordinates length must match yplus_values length")

    thresholds = _thresholds_for(wall_treatment)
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
        reason = f"Detected {non_finite} invalid/non-finite/negative y+ or area entries."
        return {
            "zone": zone_name,
            "wall_treatment": wall_treatment,
            "status": FAIL,
            "reason": reason,
            "confidence": {
                "level": "INSUFFICIENT",
                "limitations": ["Invalid or non-finite wall samples prevent a distribution audit."],
            },
            "metrics": {
                "invalid_samples": non_finite,
                "sample_count": len(yplus_values),
            },
            "thresholds": thresholds,
            "sensitivity": {},
            "rollback": {"required": True, "target": "L0"},
        }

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
            status = EVIDENCE_COMPLETE
        elif effective >= 60.0:
            status = "WARN"
            reasons.append(
                f"SST auto-wall valid coverage ([0,1]+[30,300]) is {effective:.1f}% (< 80%) or >300 is {b_over:.1f}% (> 10%)."
            )
        else:
            status = FAIL
            reasons.append(
                f"SST auto-wall valid coverage is only {effective:.1f}% (< 60%); buffer={b_buf:.1f}%, >300={b_over:.1f}%."
            )
    elif any(k in wt for k in ("wall_fn", "wall_function", "standard", "scalable", "non-equilibrium")):
        if b_log >= 80.0 and b_buf <= 15.0:
            status = EVIDENCE_COMPLETE
        elif b_log >= 60.0:
            status = "WARN"
            reasons.append(f"Log-law band [30,300] covers {b_log:.1f}% (< 80%) or buffer (1,30) is {b_buf:.1f}% (> 15%).")
        else:
            status = FAIL
            reasons.append(f"Log-law band [30,300] covers only {b_log:.1f}% (< 60%); buffer={b_buf:.1f}%, >300={b_over:.1f}%.")
    elif any(k in wt for k in ("resolved", "enhanced", "sst", "omega", "low_re", "low-re")):
        if b_res5 >= 90.0 and w_mean <= 2.0:
            status = EVIDENCE_COMPLETE
        elif b_res5 >= 75.0:
            status = "WARN"
            reasons.append(f"Resolved near-wall band (y+<=5) is {b_res5:.1f}%, area-weighted mean={w_mean:.2f}.")
        else:
            status = FAIL
            reasons.append(f"Near-wall mesh too coarse for resolved treatment: y+<=5 covers only {b_res5:.1f}%, mean={w_mean:.2f}.")
    else:
        status = UNKNOWN
        reasons.append(f"Unrecognized wall_treatment={wall_treatment!r}; distribution computed without target rule.")

    max_pos = max(range(len(clean_y)), key=lambda i: clean_y[i])
    orig_max_idx = clean_idx[max_pos]
    max_location: dict[str, Any] = {
        "face_index": orig_max_idx,
        "yplus_max": round(clean_y[max_pos], 4),
        "coords": [round(float(c), 6) for c in coordinates[orig_max_idx]] if coordinates is not None else None,
    }

    stats = {
        "min": round(min(clean_y), 4),
        "p50": round(_weighted_quantile(clean_y, clean_a, 0.50), 4),
        "mean": round(w_mean, 4),
        "p95": round(_weighted_quantile(clean_y, clean_a, 0.95), 4),
        "p99": round(_weighted_quantile(clean_y, clean_a, 0.99), 4),
        "max": round(max(clean_y), 4),
    }
    area_fraction_pct = {
        "viscous_le_1": round(b_visc, 2),
        "near_wall_1_to_5": round(b_1_5, 2),
        "buffer_5_to_30": round(b_5_30, 2),
        "log_law_30_to_300": round(b_log, 2),
        "coarse_gt_300": round(b_over, 2),
    }
    compatibility_metrics = {
        "resolved_le_5": round(b_res5, 2),
        "buffer_1_to_30": round(b_buf, 2),
        "sst_auto_valid_coverage": round(b_visc + b_log, 2),
    }
    return {
        "zone": zone_name,
        "wall_treatment": wall_treatment,
        "face_count": len(clean_y),
        "area_weighted": face_areas is not None,
        "total_area": round(total_area, 6),
        "max_location": max_location,
        "stats": stats,
        "area_fraction_pct": area_fraction_pct,
        "compatibility_metrics": compatibility_metrics,
        "confidence": {
            "level": (
                "HIGH"
                if status == EVIDENCE_COMPLETE and face_areas is not None
                else "MEDIUM"
                if status == EVIDENCE_COMPLETE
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
        "metrics": {
            "stats": stats,
            "area_fraction_pct": area_fraction_pct,
            "compatibility_metrics": compatibility_metrics,
            "face_count": len(clean_y),
            "area_weighted": face_areas is not None,
            "total_area": round(total_area, 6),
            "max_location": max_location,
        },
        "thresholds": thresholds,
        "sensitivity": {},
        "rollback": {"required": status == FAIL, "target": "L0" if status == FAIL else None},
    }


def yplus_receipt(result: dict[str, Any], *, source: str | None = None) -> dict[str, Any]:
    """Adapt a pure y+ computation to the unified in-memory L4a receipt."""
    provenance = {
        "zone": result.get("zone"),
        "wall_treatment": result.get("wall_treatment"),
        "source": source or "inline-arrays",
    }
    return build_l4a_receipt(
        result,
        kind=_YPLUS_KIND,
        producer=_YPLUS_PRODUCER,
        metrics=result.get("metrics"),
        thresholds=result.get("thresholds"),
        warnings=result.get("reasons") or result.get("reason"),
        sensitivity=result.get("sensitivity"),
        rollback=result.get("rollback"),
        provenance=provenance,
    )


def _deliver(
    result: dict[str, Any],
    *,
    source: str | None,
    run_dir: str | Path | None,
) -> dict[str, Any]:
    receipt = yplus_receipt(result, source=source)
    if run_dir is not None:
        return commit_l4a_receipt(receipt, run_dir, _YPLUS_FILENAME)
    return receipt


def audit_yplus_arrays(
    yplus_values: list[float],
    *,
    face_areas: list[float] | None = None,
    coordinates: list[list[float]] | None = None,
    wall_treatment: str = "wall_function",
    zone_name: str = "all_walls",
    run_dir: str | Path | None = None,
) -> dict[str, Any]:
    result = _compute_yplus(
        yplus_values,
        face_areas=face_areas,
        coordinates=coordinates,
        wall_treatment=wall_treatment,
        zone_name=zone_name,
    )
    return _deliver(result, source=None, run_dir=run_dir)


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
    result = _compute_yplus(
        y_vals,
        face_areas=areas,
        coordinates=coords,
        wall_treatment=wall_treatment,
        zone_name=zone_name or src.stem,
    )
    return _deliver(result, source=str(src), run_dir=run_dir)


__all__ = ["audit_yplus_arrays", "audit_yplus_csv", "yplus_receipt"]

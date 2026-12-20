"""Deterministic figure quality audit: ROI non-blank, text bbox collision, shared colorbar, and manifest integrity."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def check_image_content(
    rgb_array: Any,
    *,
    roi_box: tuple[int, int, int, int] | None = None,
    uniform_field_expected: bool = False,
) -> dict[str, Any]:
    """Detect all-white, all-black, uniform, or blank-ROI images deterministically.

    `roi_box` is `(y0, x0, y1, x1)` in pixel coordinates restricting the check to the plot interior.
    """
    arr = np.asarray(rgb_array, dtype=np.float32)
    if arr.ndim != 3 or arr.shape[2] < 3 or arr.size == 0:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "invalid_image_shape",
            "shape": list(arr.shape),
        }

    rgb = arr[:, :, :3]
    if roi_box is not None:
        y0, x0, y1, x1 = roi_box
        region = rgb[max(y0, 0) : max(y1, 0), max(x0, 0) : max(x1, 0), :]
    else:
        region = rgb

    if region.size == 0:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "empty_roi_region",
        }

    non_finite_count = int((~np.isfinite(region)).sum())
    if non_finite_count > 0:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "non_finite_pixels",
            "roi_checked": roi_box is not None,
            "non_finite_count": non_finite_count,
        }

    channel_std = region.std(axis=(0, 1))
    dynamic_range = np.ptp(region, axis=(0, 1))
    max_range = float(np.max(dynamic_range))
    is_uniform = max_range == 0.0
    is_all_white = bool(is_uniform and float(region.min()) >= 254.0)
    is_all_black = bool(is_uniform and float(region.max()) <= 1.0)

    if is_uniform and not uniform_field_expected:
        reason = "all_white_image" if is_all_white else ("all_black_image" if is_all_black else "uniform_monochrome_image")
        verdict = Verdict.FAIL
    else:
        reason = "content_verified"
        verdict = MECHANICAL_MAX_VERDICT

    return {
        "verdict": verdict.value,
        "reason": reason,
        "roi_checked": roi_box is not None,
        "uniform_image": is_uniform,
        "all_white": is_all_white,
        "all_black": is_all_black,
        "channel_std": [round(float(v), 4) for v in channel_std.tolist()],
        "dynamic_range": [round(float(v), 4) for v in dynamic_range.tolist()],
    }


def check_text_bbox_collisions(
    bboxes: Sequence[dict[str, Any]],
    *,
    canvas_size: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Detect overlapping text bounding boxes and canvas-edge clipping deterministically.

    Each bbox dict must have `label`, `x0`, `y0`, `x1`, `y1` with `x0 < x1` and `y0 < y1`.
    """
    collisions: list[dict[str, Any]] = []
    clipped: list[dict[str, Any]] = []
    invalid_boxes: list[dict[str, Any]] = []

    items = list(bboxes)
    valid_items: list[tuple[int, str, float, float, float, float]] = []
    for idx, b in enumerate(items):
        label = str(b.get("label", f"box_{idx}"))
        x0, y0, x1, y1 = float(b["x0"]), float(b["y0"]), float(b["x1"]), float(b["y1"])
        if not (all(math.isfinite(v) for v in (x0, y0, x1, y1)) and x0 < x1 and y0 < y1):
            invalid_boxes.append({"label": label, "bbox": [x0, y0, x1, y1]})
            continue
        valid_items.append((idx, label, x0, y0, x1, y1))
        if canvas_size is not None:
            cw, ch = float(canvas_size[0]), float(canvas_size[1])
            if x0 < 0.0 or y0 < 0.0 or x1 > cw or y1 > ch:
                clipped.append({"label": label, "bbox": [x0, y0, x1, y1]})

    for pos, (_idx, lbl, x0, y0, x1, y1) in enumerate(valid_items):
        for _j, other_lbl, ox0, oy0, ox1, oy1 in valid_items[pos + 1 :]:
            inter_w = min(x1, ox1) - max(x0, ox0)
            inter_h = min(y1, oy1) - max(y0, oy0)
            if inter_w > 0.0 and inter_h > 0.0:
                collisions.append(
                    {
                        "a": lbl,
                        "b": other_lbl,
                        "overlap_area": round(inter_w * inter_h, 4),
                    }
                )

    verdict = Verdict.FAIL if (collisions or clipped or invalid_boxes) else MECHANICAL_MAX_VERDICT
    return {
        "verdict": verdict.value,
        "checked_boxes": len(items),
        "collision_count": len(collisions),
        "collisions": collisions,
        "clipped_count": len(clipped),
        "clipped": clipped,
        "invalid_count": len(invalid_boxes),
        "invalid_boxes": invalid_boxes,
    }


def check_shared_colorbar_consistency(
    panel_ranges: Sequence[tuple[float, float]],
    colorbar_range: tuple[float, float],
    *,
    tol: float = 1e-9,
) -> dict[str, Any]:
    """Verify that a shared colorbar `[cb_min, cb_max]` covers every panel's true `[min, max]`."""
    if not panel_ranges:
        return {
            "verdict": Verdict.UNKNOWN.value,
            "reason": "no_panel_ranges_supplied",
        }
    cb_min, cb_max = float(colorbar_range[0]), float(colorbar_range[1])
    if not (math.isfinite(cb_min) and math.isfinite(cb_max)):
        return {"verdict": Verdict.FAIL.value, "reason": "non_finite_colorbar_range"}
    if cb_min > cb_max:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "inverted_colorbar_range",
        }

    for lo, hi in panel_ranges:
        if not (math.isfinite(float(lo)) and math.isfinite(float(hi))):
            return {"verdict": Verdict.FAIL.value, "reason": "non_finite_panel_range"}

    global_min = min(float(lo) for lo, _ in panel_ranges)
    global_max = max(float(hi) for _, hi in panel_ranges)
    under_clipped = cb_min > global_min + tol
    over_clipped = cb_max < global_max - tol

    if under_clipped or over_clipped:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "shared_colorbar_clips_panel_extrema",
            "colorbar_range": [cb_min, cb_max],
            "true_global_range": [global_min, global_max],
            "under_clipped": under_clipped,
            "over_clipped": over_clipped,
        }

    return {
        "verdict": MECHANICAL_MAX_VERDICT.value,
        "reason": "shared_colorbar_covers_all_panels",
        "colorbar_range": [cb_min, cb_max],
        "true_global_range": [global_min, global_max],
    }


def audit_figure_manifest(manifest_path: str | Path) -> dict[str, Any]:
    """Verify every figure entry in `figure_manifest.json` against live disk SHA-256 hashes."""
    mpath = Path(manifest_path).resolve()
    if not mpath.is_file():
        return {
            "verdict": Verdict.UNKNOWN.value,
            "reason": "manifest_not_found",
            "manifest_path": str(mpath),
        }

    try:
        data = json.loads(mpath.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": f"invalid_manifest_json:{exc}",
        }
    figures = data.get("figures") if isinstance(data, dict) else None
    if not isinstance(figures, list):
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "invalid_manifest_structure",
        }

    mismatches: list[dict[str, Any]] = []
    base = mpath.parent
    for entry in figures:
        fid = str(entry.get("figure_id", "unknown"))
        for key_path, key_sha in (("image_rel_path", "image_sha256"), ("recipe_rel_path", "recipe_sha256")):
            rel = entry.get(key_path)
            exp_sha = entry.get(key_sha)
            if not rel or not exp_sha:
                continue
            try:
                target = resolve_confined_path(base / str(rel), [base], must_exist=False)
            except PathSecurityError as exc:
                mismatches.append({"figure_id": fid, "field": key_path, "reason": f"path_escape:{exc}"})
                continue
            if not target.is_file():
                mismatches.append({"figure_id": fid, "field": key_path, "reason": "file_missing"})
                continue
            live_sha = sha256_file(target)
            if live_sha != str(exp_sha):
                mismatches.append(
                    {
                        "figure_id": fid,
                        "field": key_sha,
                        "expected": str(exp_sha),
                        "actual": live_sha,
                    }
                )

    verdict = Verdict.FAIL if mismatches else (MECHANICAL_MAX_VERDICT if figures else Verdict.NOT_APPLICABLE)
    return {
        "verdict": verdict.value,
        "checked_figures": len(figures),
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }

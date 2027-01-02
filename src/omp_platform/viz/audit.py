"""Deterministic figure quality audit: ROI non-blank, text bbox collision, shared colorbar, and manifest integrity."""
from __future__ import annotations

import hashlib
import csv
import json
import zlib
import math
import re
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def effective_dpi(pixels, width_pt, height_pt):
    """Physical resolution from decoded pixels and the intended print box."""
    if not all(math.isfinite(v) and v > 0 for v in (*pixels, width_pt, height_pt)):
        raise ValueError("VIZ_INVALID_RESOLUTION")
    return min(pixels[0]*72/width_pt, pixels[1]*72/height_pt)


def _opaque_statistics(rgb):
    """Full-resolution 8-bit statistics using bounded row tiles and exact median ranks."""
    count = rgb.shape[0] * rgb.shape[1]
    histogram = np.zeros((3, 256), dtype=np.int64)
    step = max(1, 262144 // rgb.shape[1])
    for first in range(0, rgb.shape[0], step):
        tile = rgb[first:first+step]
        for i in range(3):
            histogram[i] += np.bincount(tile[:, :, i].ravel(), minlength=256)
    ranks = [(count - 1) // 2 + 1, count // 2 + 1]
    median = np.array([np.searchsorted(row.cumsum(), ranks).mean() for row in histogram])
    levels = np.arange(256, dtype=float)
    means = histogram @ levels / count
    std = np.sqrt((histogram * (levels - means[:, None])**2).sum(axis=1) / count)
    span = np.array([np.ptp(np.flatnonzero(row)) for row in histogram])
    # Per-channel lookup avoids converting a full page to three float arrays.
    different = np.abs(levels - median[:, None]) > 3.
    non_background = 0
    for first in range(0, rgb.shape[0], step):
        tile = rgb[first:first+step]
        changed = different[0, tile[:, :, 0]]
        for i in (1, 2):
            changed |= different[i, tile[:, :, i]]
        non_background += np.count_nonzero(changed)
    return std, span, non_background / count


def check_image_content(
    rgb_array: Any,
    *,
    roi_box: tuple[int, int, int, int] | None = None,
    uniform_field_expected: bool = False,
    min_non_background_ratio: float = 0.005,
) -> dict[str, Any]:
    """Detect all-white, all-black, uniform, or nearly-blank-ROI images deterministically.

    `roi_box` is `(y0, x0, y1, x1)` in pixel coordinates restricting the check to the plot interior.
    """
    raw_arr = np.asarray(rgb_array)
    if raw_arr.ndim != 3 or raw_arr.shape[2] < 3 or raw_arr.size == 0:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": "invalid_image_shape",
            "shape": list(raw_arr.shape),
        }

    rgb = raw_arr[:, :, :3]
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

    if raw_arr.dtype == np.uint8 and (raw_arr.shape[2] == 3 or
                                      raw_arr.shape[2] == 4 and raw_arr[:, :, 3].min() == 255):
        channel_std, dynamic_range, non_bg_ratio = _opaque_statistics(region)
        pixel_scale_normalized = False
    else:
        region = region.astype(np.float32, copy=False)
        non_finite_count = int((~np.isfinite(region)).sum())
        if non_finite_count > 0:
            return {
                "verdict": Verdict.FAIL.value,
                "reason": "non_finite_pixels",
                "roi_checked": roi_box is not None,
                "non_finite_count": non_finite_count,
            }

        pixel_scale_normalized = False
        if np.issubdtype(raw_arr.dtype, np.floating) and float(region.min()) >= 0.0 and float(region.max()) <= 1.0:
            region = region * 255.0
            pixel_scale_normalized = True

        if raw_arr.shape[2] == 4:
            alpha = raw_arr[:, :, 3:4]
            if roi_box is not None:
                alpha = alpha[max(y0, 0):max(y1, 0), max(x0, 0):max(x1, 0)]
            alpha = alpha.astype(np.float32, copy=False)
            if not pixel_scale_normalized:
                alpha = alpha / 255.
            if not np.isfinite(alpha).all() or alpha.min() < 0 or alpha.max() > 1 or not alpha.any():
                return {"verdict": Verdict.FAIL.value, "reason": "invisible_or_invalid_alpha"}
            region = region * alpha + 255. * (1. - alpha)

        channel_std = region.std(axis=(0, 1))
        dynamic_range = np.ptp(region, axis=(0, 1))
        # Guard against single-pixel bypass: measure fraction of pixels distinct from dominant median background
        bg_color = np.median(region.reshape(-1, 3), axis=0)
        max_channel_diff = np.max(np.abs(region - bg_color), axis=2)
        non_bg_ratio = float(np.mean(max_channel_diff > 3.0))

    max_range = float(np.max(dynamic_range))
    is_uniform = max_range == 0.0
    is_all_white = bool(is_uniform and float(region.min()) >= 254.0)
    is_all_black = bool(is_uniform and float(region.max()) <= 1.0)

    if is_uniform and not uniform_field_expected:
        reason = "all_white_image" if is_all_white else ("all_black_image" if is_all_black else "uniform_monochrome_image")
        verdict = Verdict.FAIL
    elif not uniform_field_expected and non_bg_ratio < float(min_non_background_ratio):
        reason = "nearly_blank_image"
        verdict = Verdict.FAIL
    else:
        reason = "content_verified"
        verdict = MECHANICAL_MAX_VERDICT

    return {
        "verdict": verdict.value,
        "reason": reason,
        "roi_checked": roi_box is not None,
        "pixel_scale_normalized": pixel_scale_normalized,
        "uniform_image": is_uniform,
        "all_white": is_all_white,
        "all_black": is_all_black,
        "non_background_ratio": round(non_bg_ratio, 6),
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


def audit_figure_manifest(manifest_path: str | Path, *, allowed_roots=None) -> dict[str, Any]:
    """Verify every figure entry in `figure_manifest.json` against live disk SHA-256 hashes."""
    mpath = Path(manifest_path).resolve()
    if not mpath.is_file():
        return {
            "verdict": Verdict.UNKNOWN.value,
            "reason": "manifest_not_found",
            "manifest_path": str(mpath),
        }

    try:
        raw = mpath.read_bytes()
        data = json.loads(raw)
    except (ValueError, OSError) as exc:
        return {
            "verdict": Verdict.FAIL.value,
            "reason": f"invalid_manifest_json:{exc}",
        }
    if not isinstance(data, dict):
        return {"verdict": Verdict.FAIL.value, "reason": "invalid_manifest_structure"}
    result = _audit_entries(mpath.parent, data)
    if (result['verdict'] != Verdict.FAIL.value and mpath.name == 'figure_manifest.json'
            and mpath.parent.name == 'figures' and mpath.parent.parent.name == 'result'):
        # A portable export can be audited without a ledger. In a Run, the current
        # publication also binds the complete list, including entries removed wholesale.
        from ..store import RunStore
        from ..store._publication import verified_group
        store = RunStore(mpath.parents[2])
        try:
            if allowed_roots is not None:
                resolve_confined_path(store.db_path, allowed_roots)
            if not resolve_confined_path(store.db_path, [store.run_dir]).is_file():
                return result
            kind = 'study' if data.get('kind') == 'study' else 'figures'
            group = verified_group(store, kind)
            if group or data.get('schema_version') == 2:
                if (not group or data.get('run_id') != store.run_dir.name or not any(
                        f['rel_path'] == mpath.relative_to(store.run_dir).as_posix()
                        and f['role'] == 'figure_manifest' and f['sha256'] == hashlib.sha256(raw).hexdigest()
                        for f in group['files'])):
                    raise ValueError('figure_publication_mismatch')
        except (ValueError, KeyError, TypeError, OSError):
            return {"verdict": Verdict.FAIL.value, "reason": "figure_publication_mismatch"}
    return result


def _bound_outputs(data, entry):
    fid = entry["figure_id"]
    if (not data.get("run_id") or data["run_id"] != entry.get("run_id")
            or entry.get("recipe_rel_path") != fid + ".recipe.json"):
        return False
    outputs = {}
    for kind, suffix in (("image", "png"), ("pdf", "pdf"), ("svg", "svg")):
        rel = entry.get(kind + "_rel_path")
        if rel:
            if rel != f"single/{fid}.{suffix}":
                return False
            outputs[kind] = entry.get(kind + "_sha256")
    return (outputs == entry.get("outputs")
            and ("image" in outputs) == ("qc_verdict" in entry)
            and (not outputs or "image" in outputs))


def _audit_entries(base, data, *, file_digest=None):
    figures = data.get("figures")
    if not isinstance(figures, list):
        return {"verdict": Verdict.FAIL.value, "reason": "invalid_manifest_structure"}
    mismatches: list[dict[str, Any]] = []
    seen = set()
    verified = []
    for entry in figures:
        if not isinstance(entry, dict) or not isinstance(entry.get("figure_id"), str):
            return {"verdict": Verdict.FAIL.value, "reason": "invalid_figure_entry"}
        fid = entry["figure_id"]
        if not fid or fid.casefold() in seen:
            mismatches.append({"figure_id": fid, "reason": "duplicate_or_empty_figure_id"})
        seen.add(fid.casefold())
        bound = data.get("schema_version") == 2 and not entry.get("legacy")
        if (bound and not _bound_outputs(data, entry)) or ('qc_verdict' in entry and (
                not entry.get('image_sha256') or not entry.get('recipe_sha256'))):
            mismatches.append({"figure_id": fid, "reason": "figure_outputs_mismatch"})
        supplements = entry.get("supplement_sha256", {})
        if not isinstance(supplements, dict):
            return {"verdict": Verdict.FAIL.value, "reason": "invalid_supplements"}
        if ("measurement_version" in entry or fid+".measurements.json" in supplements
            or "products" in entry or fid+".support.zlib" in supplements) and not entry.get("recipe_rel_path"):
            mismatches.append({"figure_id": fid, "reason": "missing_measurement_recipe"})
        for name, expected in supplements.items():
            try:
                target = resolve_confined_path(base / name, [base], must_exist=True)
                if target.parent != base or not target.is_file() or sha256_file(target) != expected:
                    raise ValueError("supplement_changed")
            except (PathSecurityError, ValueError, OSError):
                mismatches.append({"figure_id": fid, "field": name, "reason": "supplement_changed"})
        for key_path, key_sha in (
            ("image_rel_path", "image_sha256"),
            ("tiff_rel_path", "tiff_sha256"),
            ("pdf_rel_path", "pdf_sha256"),
            ("svg_rel_path", "svg_sha256"),
            ("recipe_rel_path", "recipe_sha256"),
        ):
            rel = entry.get(key_path)
            exp_sha = entry.get(key_sha)
            if not rel and not exp_sha:
                continue
            if rel and not exp_sha:
                mismatches.append(
                    {"figure_id": fid, "field": key_sha, "reason": "missing_sha256_for_declared_path"}
                )
                continue
            if exp_sha and not rel:
                mismatches.append(
                    {"figure_id": fid, "field": key_path, "reason": "missing_path_for_declared_sha256"}
                )
                continue
            try:
                target = resolve_confined_path(base / str(rel), [base], must_exist=False)
            except PathSecurityError as exc:
                mismatches.append({"figure_id": fid, "field": key_path, "reason": f"path_escape:{exc}"})
                continue
            if not target.is_file():
                mismatches.append({"figure_id": fid, "field": key_path, "reason": "file_missing"})
                continue
            live_sha = file_digest(target, sha256_file) if file_digest else sha256_file(target)
            if live_sha != str(exp_sha):
                mismatches.append(
                    {
                        "figure_id": fid,
                        "field": key_sha,
                        "expected": str(exp_sha),
                        "actual": live_sha,
                    }
                )
            elif key_path == "recipe_rel_path":
                try:
                    recipe = json.loads(target.read_bytes())
                except (ValueError, OSError):
                    recipe = None
                if not isinstance(recipe, dict) or any(
                    k in recipe and k in entry and recipe[k] != entry[k]
                    for k in ("figure_id", "template", "data_sha256", "solution_sha256", "case_sha256")
                ) or (bound and (
                    recipe.get("resolved_backend") != entry.get("renderer")
                    or any(recipe.get(k) != entry.get(k) for k in (
                        "run_id", "figure_id", "template", "case_sha256", "solution_sha256", "outputs",
                        "unit", "source_field", "field_display", "preset", "data_sha256", "shared_colorbar_range",
                        "plan_sha256", "intent_sha256", "execution_sha256", "supplement_sha256", "measurement_version"))
                )):
                    mismatches.append({"figure_id": fid, "reason": "figure_recipe_mismatch"})

                elif (entry.get("measurement_version") is not None or "measurement_version" in recipe
                      or "products" in entry or fid+".support.zlib" in supplements
                      or "products" in recipe or isinstance(recipe.get("request"), dict) and "analysis" in recipe["request"]
                      or fid+".measurements.json" in supplements) and not any(
                          m["figure_id"] == fid for m in mismatches):
                    from .measurements import verify
                    try:
                        verify(base, entry, recipe)
                        verified.append(fid)
                    except (ValueError, TypeError, KeyError, OSError, IndexError, StopIteration, AttributeError,
                            ArithmeticError, PathSecurityError, zlib.error, csv.Error) as exc:
                        mismatches.append({"figure_id": fid, "reason": "figure_semantic_mismatch", "detail": str(exc)})

    verdict = Verdict.FAIL if mismatches else (MECHANICAL_MAX_VERDICT if figures else Verdict.NOT_APPLICABLE)
    return {
        "verdict": verdict.value,
        "checked_figures": len(figures),
        "semantic_verified": verified,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }


_POW10_LABEL_RE = re.compile(r"^\$?\s*10\s*\^\s*\{?\s*([+-]?\d+(?:\.\d+)?)\s*\}?\s*\$?$")
_HEX_HASH_RE = re.compile(r"`([0-9a-fA-F]{12,64})`")


def _parse_tick_label(label: str) -> float | None:
    s = label.strip().replace("\u2212", "-")
    m = _POW10_LABEL_RE.match(s)
    if m:
        return 10.0 ** float(m.group(1))
    s_clean = s.replace("$", "").replace(",", "").strip()
    try:
        val = float(s_clean)
        return val if math.isfinite(val) else None
    except ValueError:
        return None


def _decimal_places(label: str) -> int | None:
    s = label.strip().replace("\u2212", "-").replace("$", "").replace(",", "")
    if "e" in s.lower() or "^" in s:
        return None
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", s):
        return None
    return len(s.split(".")[1]) if "." in s else 0


def check_colorbar_ticks(
    ticks: Sequence[float],
    tick_labels: Sequence[str] | None = None,
    *,
    scale: str = "linear",
    true_range: tuple[float, float] | None = None,
    tol: float = 1e-6,
    label_rel_tol: float = 0.05,
) -> dict[str, Any]:
    """Verify colorbar tick uniformity, decimal-place consistency, label honesty, and zero clipping."""
    vals = [float(t) for t in ticks]
    if len(vals) < 2:
        return {"verdict": Verdict.FAIL.value, "reason": "insufficient_ticks"}
    if not all(math.isfinite(v) for v in vals):
        return {"verdict": Verdict.FAIL.value, "reason": "non_finite_ticks"}
    if any(vals[i] >= vals[i + 1] for i in range(len(vals) - 1)):
        return {"verdict": Verdict.FAIL.value, "reason": "ticks_not_strictly_increasing"}

    issues: list[str] = []
    if true_range is not None:
        lo, hi = float(true_range[0]), float(true_range[1])
        if vals[0] > lo + tol or vals[-1] < hi - tol:
            issues.append("colorbar_clips_true_range")

    if scale == "linear":
        diffs = [vals[i + 1] - vals[i] for i in range(len(vals) - 1)]
        mean_diff = sum(diffs) / len(diffs)
        if mean_diff <= 0.0 or any(abs(d - mean_diff) / mean_diff > tol for d in diffs):
            issues.append("non_uniform_tick_spacing")
        if tick_labels is not None:
            if len(tick_labels) != len(vals):
                issues.append("tick_label_count_mismatch")
            else:
                decs = [_decimal_places(str(lbl)) for lbl in tick_labels]
                numeric_decs = [d for d in decs if d is not None]
                if numeric_decs and len(set(numeric_decs)) > 1:
                    issues.append("inconsistent_decimal_places")
                for tv, lbl in zip(vals, tick_labels):
                    parsed = _parse_tick_label(str(lbl))
                    if parsed is None or not math.isclose(parsed, tv, rel_tol=0, abs_tol=mean_diff * 1e-8):
                        issues.append(f"misleading_linear_label:{lbl}!={tv:g}")
    elif scale in ("log", "symlog"):
        if tick_labels is not None:
            if len(tick_labels) != len(vals):
                issues.append("tick_label_count_mismatch")
            else:
                for tv, lbl in zip(vals, tick_labels):
                    parsed = _parse_tick_label(str(lbl))
                    if parsed is None:
                        issues.append(f"unparseable_log_label:{lbl}")
                        continue
                    denom = max(abs(tv), 1.0)
                    if abs(parsed - tv) / denom > label_rel_tol:
                        issues.append(f"misleading_log_label:{lbl}!={tv:g}")
    else:
        return {"verdict": Verdict.FAIL.value, "reason": f"unsupported_scale:{scale}"}

    verdict = Verdict.FAIL if issues else MECHANICAL_MAX_VERDICT
    return {
        "verdict": verdict.value,
        "scale": scale,
        "tick_count": len(vals),
        "issues": issues,
    }


def audit_report_figure_hashes(
    report_md_path: str | Path,
    manifest_path: str | Path,
    *,
    min_prefix_len: int = 12,
) -> dict[str, Any]:
    """Cross-check backticked SHA-256 prefixes in a Markdown report against `figure_manifest.json`."""
    rpath = Path(report_md_path).resolve()
    mpath = Path(manifest_path).resolve()
    if not rpath.is_file():
        return {"verdict": Verdict.UNKNOWN.value, "reason": "report_not_found"}
    if not mpath.is_file():
        return {"verdict": Verdict.UNKNOWN.value, "reason": "manifest_not_found"}

    data = json.loads(mpath.read_text(encoding="utf-8"))
    figures = data.get("figures", []) if isinstance(data, dict) else []
    by_id: dict[str, set[str]] = {}
    for entry in figures:
        fid = str(entry.get("figure_id", "")).strip()
        if not fid:
            continue
        shas = {
            str(entry[k]).lower()
            for k in ("image_sha256", "pdf_sha256", "svg_sha256", "recipe_sha256")
            if entry.get(k)
        }
        by_id[fid] = shas

    mismatches: list[dict[str, Any]] = []
    checked_rows = 0
    for line_no, line in enumerate(rpath.read_text(encoding="utf-8").splitlines(), start=1):
        if "|" not in line:
            continue
        matched_id = next((fid for fid in by_id if f"`{fid}`" in line), None)
        if matched_id is None:
            continue
        hashes = [h.lower() for h in _HEX_HASH_RE.findall(line) if len(h) >= min_prefix_len]
        if not hashes:
            continue
        checked_rows += 1
        valid_full = by_id[matched_id]
        for h in hashes:
            if not any(full.startswith(h) for full in valid_full):
                mismatches.append(
                    {"line": line_no, "figure_id": matched_id, "reported_hash": h}
                )

    verdict = Verdict.FAIL if mismatches else (MECHANICAL_MAX_VERDICT if checked_rows else Verdict.NOT_APPLICABLE)
    return {
        "verdict": verdict.value,
        "checked_rows": checked_rows,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }

"""Smart collision-free, wall-aware, auto-contrast contour isoline labeling."""
from __future__ import annotations

from typing import Any

import matplotlib.patheffects as patheffects
import numpy as np


def _min_dist(pts: np.ndarray, ref_pts: np.ndarray, ref_tree=None) -> np.ndarray:
    if ref_tree is not None:
        return np.asarray(ref_tree.query(pts)[0], dtype=float)
    if ref_pts.size == 0:
        return np.full(len(pts), np.inf, dtype=float)
    try:
        from scipy.spatial import cKDTree  # type: ignore

        return np.asarray(cKDTree(ref_pts).query(pts)[0], dtype=float)
    except ImportError:
        dists = np.linalg.norm(pts[:, None, :] - ref_pts[None, :, :], axis=-1)
        return np.asarray(dists.min(axis=1), dtype=float)


def _auto_contrast_color(level_val: float, cmap_obj, norm_obj) -> tuple[str, str]:
    """Return ``(text_color, halo_color)`` based on BT.709 luminance of the colormap at ``level_val``."""
    if cmap_obj is None or norm_obj is None:
        return "#111111", "white"
    try:
        t = float(np.clip(norm_obj(level_val), 0.0, 1.0))
        r, g, b = cmap_obj(t)[:3]
        lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
        if lum < 0.48:
            return "#FFFFFF", "#111111"
        return "#111111", "#FFFFFF"
    except Exception:
        return "#111111", "white"


def place_smart_clabels(
    ax,
    cs,
    *,
    x: np.ndarray,
    y: np.ndarray,
    boundary_pts: np.ndarray | None,
    boundary_tree=None,
    layer: dict[str, Any],
    panel: dict[str, Any],
    bg_cmap=None,
    bg_norm=None,
) -> list[Any]:
    """Place isoline numeric labels away from walls and each other, with optional auto-contrast halo."""
    px_lim = panel.get("xlim") or (float(x.min()), float(x.max()))
    py_lim = panel.get("ylim") or (float(y.min()), float(y.max()))
    xlo, xhi = min(float(px_lim[0]), float(px_lim[1])), max(float(px_lim[0]), float(px_lim[1]))
    ylo, yhi = min(float(py_lim[0]), float(py_lim[1])), max(float(py_lim[0]), float(py_lim[1]))
    span_x = max(xhi - xlo, 1e-12)
    span_y = max(yhi - ylo, 1e-12)
    span_diag = float(np.hypot(span_x, span_y))

    pad_frac = float(layer.get("clabel_wall_margin", 0.12))
    min_sep = float(layer.get("clabel_min_spacing", 0.16)) * span_diag
    pad_x = pad_frac * span_x
    pad_y = pad_frac * span_y

    clabel_kw: dict[str, Any] = {
        "inline": bool(layer.get("clabel_inline", True)),
        "inline_spacing": float(layer.get("clabel_inline_spacing", 2.8)),
        "fontsize": float(layer.get("clabel_fontsize", 6.5)),
        "fmt": layer.get("clabel_fmt", "%.1f"),
    }
    if layer.get("clabel_color"):
        clabel_kw["colors"] = layer["clabel_color"]

    if layer.get("clabel_manual"):
        clabel_kw["manual"] = [tuple(float(c) for c in pt) for pt in layer["clabel_manual"]]
    else:
        b_pts = boundary_pts if boundary_pts is not None else np.empty((0, 2), dtype=float)
        min_wall_dist = float(layer.get("clabel_min_wall_fraction", 0.11)) * span_diag
        manual_pts: list[tuple[float, float]] = []
        chosen: list[np.ndarray] = []
        for lvl_segs in getattr(cs, "allsegs", []):
            cands: list[np.ndarray] = []
            for seg in lvl_segs:
                arr = np.asarray(seg, dtype=float)
                if arr.ndim != 2 or arr.shape[0] < 3:
                    continue
                inside = (
                    (arr[:, 0] >= xlo + pad_x)
                    & (arr[:, 0] <= xhi - pad_x)
                    & (arr[:, 1] >= ylo + pad_y)
                    & (arr[:, 1] <= yhi - pad_y)
                )
                if np.any(inside):
                    cands.append(arr[inside])
            if not cands:
                continue
            pts = np.vstack(cands)
            edge_dist = np.minimum(
                np.minimum(pts[:, 0] - xlo, xhi - pts[:, 0]),
                np.minimum(pts[:, 1] - ylo, yhi - pts[:, 1]),
            )
            if b_pts.size:
                wall_dist = _min_dist(pts, b_pts, ref_tree=boundary_tree)
                # Reject points hugging the circular wall boundary
                safe_wall = wall_dist >= min_wall_dist
                if not np.any(safe_wall):
                    continue
                pts = pts[safe_wall]
                edge_dist = edge_dist[safe_wall]
                wall_dist = wall_dist[safe_wall]
                base_score = np.minimum(edge_dist, wall_dist)
            else:
                base_score = edge_dist
            if chosen:
                chosen_arr = np.vstack(chosen)
                peer_dist = _min_dist(pts, chosen_arr)
                far_mask = peer_dist >= min_sep
                if np.any(far_mask):
                    idx_local = int(np.argmax(base_score[far_mask]))
                    best = pts[far_mask][idx_local]
                else:
                    # Skip label rather than colliding with an existing label
                    if float(peer_dist.max()) < 0.65 * min_sep:
                        continue
                    best = pts[int(np.argmax(peer_dist + 0.25 * base_score))]
            else:
                best = pts[int(np.argmax(base_score))]
            chosen.append(best)
            manual_pts.append((float(best[0]), float(best[1])))
        if manual_pts:
            clabel_kw["manual"] = manual_pts

    texts = ax.clabel(cs, **clabel_kw) or []
    auto_contrast = bool(layer.get("clabel_auto_contrast", True)) and not layer.get("clabel_color")
    halo = bool(layer.get("clabel_halo", True))
    upright = bool(layer.get("clabel_upright", True))
    if texts:
        levels_arr = list(getattr(cs, "levels", []))
        for idx, txt in enumerate(texts):
            if upright:
                txt.set_rotation(0.0)
            if auto_contrast and bg_cmap is not None and bg_norm is not None:
                try:
                    val = float(str(txt.get_text()).strip().rstrip("%°"))
                except ValueError:
                    val = float(levels_arr[idx]) if idx < len(levels_arr) else 0.0
                fg, bg = _auto_contrast_color(val, bg_cmap, bg_norm)
                txt.set_color(fg)
            else:
                bg = str(layer.get("clabel_halo_color", "white"))
            if halo:
                txt.set_path_effects([patheffects.withStroke(linewidth=1.15, foreground=bg, alpha=0.88)])
    return list(texts)

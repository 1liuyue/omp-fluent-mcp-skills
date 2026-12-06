"""Shared offline visualization primitives for fluent_viz_worker and figure_composer."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

UNIT_ALIASES: dict[str, str] = {
    "pascal": "Pa",
    "pascals": "Pa",
    "pascal(s)": "Pa",
    "meter": "m",
    "meters": "m",
    "metre": "m",
    "metres": "m",
    "sec": "s",
    "second": "s",
    "seconds": "s",
    "kelvin": "K",
    "degree": "deg",
    "degrees": "deg",
    "1": "dimensionless",
    "-": "dimensionless",
    "none": "dimensionless",
    "dimensionless": "dimensionless",
}

BANNED_CMAPS = frozenset({
    "jet",
    "rainbow",
    "hsv",
    "gist_rainbow",
    "fluent",
    "fluent_rainbow",
})


def cmap_base_name(name: Any) -> str:
    """Return the colormap family, ignoring a slice and a reversed ``_r`` suffix."""
    if not isinstance(name, str):
        return ""
    base = name.strip().split("[", 1)[0].strip().lower()
    if base.endswith("_r") and len(base) > 2:
        base = base[:-2]
    return base


def reject_banned_cmap(name: Any) -> None:
    """Refuse rainbow maps. One rule for the composer, the 3D worker and GIF palettes."""
    if cmap_base_name(name) in BANNED_CMAPS:
        raise ValueError(
            f"colormap {name!r} is banned for publication figures; "
            "rainbow/jet maps, including fluent and fluent_rainbow, are not allowed. "
            "Use viridis, cividis, plasma[0.05:0.84], or cmc.*"
        )

SEQUENTIAL_CMAP = "viridis"
SIGNED_CMAP = "coolwarm"


def publication_cmap(name: str) -> str:
    """Return ``name`` after refusing rainbow maps, including ``jet``."""
    reject_banned_cmap(name)
    return str(name)



def canonical_unit(value: Any) -> str:
    """Normalise common unit names while preserving case-sensitive SI symbols."""
    raw = str(value or "").strip()
    return UNIT_ALIASES.get(raw.lower(), raw) if raw else ""


def weld_vertex_indices(pts: np.ndarray, tol: float = 1e-6) -> np.ndarray:
    """Map coincident vertices within relative tolerance to canonical 0..K-1 indices."""
    arr = np.asarray(pts, dtype=float)
    n_pts = len(arr)
    if n_pts == 0:
        return np.empty(0, dtype=int)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 3)
    span = float(np.linalg.norm(arr.max(axis=0) - arr.min(axis=0)))
    eps = max(float(tol) * max(span, 1.0), 1e-12)
    try:
        from scipy.spatial import cKDTree

        pairs = cKDTree(arr).query_pairs(r=eps)
        if not pairs:
            return np.arange(n_pts, dtype=int)
        parent = list(range(n_pts))

        def _find(node: int) -> int:
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        for a, b in pairs:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                if ra < rb:
                    parent[rb] = ra
                else:
                    parent[ra] = rb
        roots = np.array([_find(i) for i in range(n_pts)], dtype=int)
        _, inverse = np.unique(roots, return_inverse=True)
        return inverse.astype(int)
    except ImportError:
        _, inverse = np.unique(np.round(arr / eps).astype(np.int64), axis=0, return_inverse=True)
        return inverse.astype(int)


def count_duplicate_vertices(pts: np.ndarray, tol: float = 1e-6) -> int:
    """Count coincident vertices collapsed by seam welding."""
    arr = np.asarray(pts, dtype=float)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 3)
    if not len(arr):
        return 0
    remap = weld_vertex_indices(arr, tol=tol)
    return int(len(arr) - (int(remap.max()) + 1))


def area_weighted_cell_to_point(
    pts: np.ndarray,
    flat_faces: np.ndarray,
    cell_values: np.ndarray,
    *,
    fill_orphan_only: bool = False,
) -> np.ndarray:
    """Area-weighted vertex averaging from cell-centered face values across welded seam vertices."""
    arr_pts = np.asarray(pts, dtype=float)
    n_pts = len(arr_pts)
    if n_pts == 0:
        return np.empty(0, dtype=float)
    arr_vals = np.asarray(cell_values, dtype=float)
    is_1d = arr_vals.ndim == 1
    vals = arr_vals[:, None] if is_1d else arr_vals
    remap = weld_vertex_indices(arr_pts)
    n_canon = int(remap.max()) + 1
    canon_pts = np.zeros((n_canon, arr_pts.shape[1]), dtype=float)
    canon_pts[remap] = arr_pts
    node_sum = np.zeros((n_canon, vals.shape[1]), dtype=float)
    node_w = np.zeros(n_canon, dtype=float)
    touched = np.zeros(n_canon, dtype=bool)
    pos = 0
    face_idx = 0
    n_flat = len(flat_faces)
    while pos < n_flat:
        count = int(flat_faces[pos])
        ids = flat_faces[pos + 1 : pos + 1 + count]
        pos += 1 + count
        canon_ids = remap[ids]
        touched[canon_ids] = True
        p = arr_pts[ids]
        p0 = p[0]
        cross_sum = np.zeros(3, dtype=float)
        for k in range(1, count - 1):
            cross_sum += np.cross(p[k] - p0, p[k + 1] - p0)
        area = 0.5 * float(np.linalg.norm(cross_sum))
        w = area if area > 0.0 else 1.0
        v_row = vals[face_idx]
        if np.isfinite(v_row).all():
            node_sum[canon_ids] += w * v_row
            node_w[canon_ids] += w
        face_idx += 1
    canon_out = np.full((n_canon, vals.shape[1]), np.nan, dtype=float)
    ok = node_w > 0.0
    canon_out[ok] = node_sum[ok] / node_w[ok, None]
    missing = ((~ok) & (~touched)) if fill_orphan_only else (~ok)
    if missing.any():
        if ok.any():
            ok_pts = canon_pts[ok]
            miss_pts = canon_pts[missing]
            dists = np.sum((miss_pts[:, None, :] - ok_pts[None, :, :]) ** 2, axis=2)
            canon_out[missing] = canon_out[ok][np.argmin(dists, axis=1)]
        elif not fill_orphan_only:
            canon_out[:] = np.nanmean(vals, axis=0)
    out = canon_out[remap]
    return out[:, 0] if is_1d else out


def build_gif_palette_image(cmap_name: str):
    """Build a 256-color GIF palette image covering cmap gradient + grayscale UI/outline."""
    import matplotlib.pyplot as plt
    from PIL import Image

    reject_banned_cmap(cmap_name)
    try:
        cmap_obj = plt.get_cmap(cmap_name)
    except Exception:
        cmap_obj = plt.get_cmap("viridis")
    grad = np.clip(np.round(cmap_obj(np.linspace(0.0, 1.0, 216))[:, :3] * 255.0), 0, 255).astype(int)
    gray_vals = np.clip(np.round(np.linspace(0.0, 255.0, 32)), 0, 255).astype(int)
    grays = np.column_stack((gray_vals, gray_vals, gray_vals))
    pad = np.array([[255, 255, 255]] * 4 + [[34, 34, 34]] * 4, dtype=int)
    palette = np.vstack((grad, grays, pad)).ravel().tolist()
    pal_img = Image.new("P", (1, 1))
    pal_img.putpalette(palette)
    return pal_img

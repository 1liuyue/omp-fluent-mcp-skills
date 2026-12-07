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


def fast_triangulate_faces(pts_3d: np.ndarray, flat_faces: np.ndarray) -> tuple[np.ndarray, int]:
    """Triangulate flat VTK face connectivity array; pure NumPy for tri/quads, PyVista for n-gons.

    Returns ``(triangles_Nx3, n_cells)``.
    """
    flat = np.asarray(flat_faces, dtype=np.int64).ravel()
    n_flat = len(flat)
    if n_flat == 0:
        return np.empty((0, 3), dtype=np.int64), 0

    # Fast path 1: uniform triangles (stride 4, all counts == 3)
    if n_flat % 4 == 0:
        reshaped = flat.reshape(-1, 4)
        if np.all(reshaped[:, 0] == 3):
            return reshaped[:, 1:4].copy(), int(len(reshaped))

    # Fast path 2: uniform quads (stride 5, all counts == 4)
    if n_flat % 5 == 0:
        reshaped = flat.reshape(-1, 5)
        if np.all(reshaped[:, 0] == 4):
            t1 = reshaped[:, [1, 2, 3]]
            t2 = reshaped[:, [1, 3, 4]]
            return np.vstack((t1, t2)), int(len(reshaped))

    # Fast path 3: mixed tri/quad without polygons (k <= 4)
    tris: list[tuple[int, int, int]] = []
    pos = 0
    n_cells = 0
    has_ngon = False
    while pos < n_flat:
        k = int(flat[pos])
        if k < 3 or pos + k >= n_flat:
            raise ValueError(f"Invalid face connectivity count {k} at offset {pos}")
        if k > 4:
            has_ngon = True
            break
        if k == 3:
            tris.append((int(flat[pos + 1]), int(flat[pos + 2]), int(flat[pos + 3])))
        else:
            a, b, c, d = int(flat[pos + 1]), int(flat[pos + 2]), int(flat[pos + 3]), int(flat[pos + 4])
            tris.append((a, b, c))
            tris.append((a, c, d))
        pos += k + 1
        n_cells += 1

    if not has_ngon:
        return (np.asarray(tris, dtype=np.int64) if tris else np.empty((0, 3), dtype=np.int64)), n_cells

    # Fallback: PyVista Ear-clipping / VTK triangulation for general polygons (k > 4)
    try:
        import pyvista as pv
    except ImportError as exc:
        raise RuntimeError("pyvista is required to triangulate polygonal (k>4) surface faces") from exc
    poly = pv.PolyData(np.asarray(pts_3d, dtype=float), faces=flat)
    tri_poly = poly.triangulate()
    triangles = np.asarray(tri_poly.faces, dtype=np.int64).reshape(-1, 4)[:, 1:]
    return triangles, int(poly.n_cells)


def spatial_poisson_subsample(coords: np.ndarray, stride: float, *, seed: int = 0) -> np.ndarray:
    """Deterministic N-D (2D or 3D) Poisson-disk greedy thinning enforcing pairwise distance >= stride."""
    step = float(stride)
    if not math.isfinite(step) or step <= 0.0:
        raise ValueError(f"spatial_stride must be positive finite, got {stride!r}")
    pts = np.asarray(coords, dtype=float)
    if pts.ndim != 2 or pts.shape[1] not in (2, 3):
        raise ValueError(f"coords must have shape (N, 2) or (N, 3), got {pts.shape}")
    n = len(pts)
    if n == 0:
        return np.empty(0, dtype=int)
    rng = np.random.default_rng(seed)
    order = rng.permutation(n)
    inv = 1.0 / step
    thresh2 = step * step * (1.0 - 1e-12)
    dim = pts.shape[1]
    grid: dict[tuple[int, ...], list[int]] = {}
    selected: list[int] = []
    if dim == 2:
        for raw_idx in order:
            idx = int(raw_idx)
            px, py = float(pts[idx, 0]), float(pts[idx, 1])
            gx, gy = math.floor(px * inv), math.floor(py * inv)
            conflict = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for cand in grid.get((gx + dx, gy + dy), ()):
                        cx, cy = float(pts[cand, 0]), float(pts[cand, 1])
                        if (px - cx) ** 2 + (py - cy) ** 2 < thresh2:
                            conflict = True
                            break
                    if conflict:
                        break
                if conflict:
                    break
            if not conflict:
                selected.append(idx)
                grid.setdefault((gx, gy), []).append(idx)
    else:
        for raw_idx in order:
            idx = int(raw_idx)
            px, py, pz = float(pts[idx, 0]), float(pts[idx, 1]), float(pts[idx, 2])
            gx, gy, gz = math.floor(px * inv), math.floor(py * inv), math.floor(pz * inv)
            conflict = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        for cand in grid.get((gx + dx, gy + dy, gz + dz), ()):
                            cx, cy, cz = float(pts[cand, 0]), float(pts[cand, 1]), float(pts[cand, 2])
                            if (px - cx) ** 2 + (py - cy) ** 2 + (pz - cz) ** 2 < thresh2:
                                conflict = True
                                break
                        if conflict:
                            break
                    if conflict:
                        break
                if conflict:
                    break
            if not conflict:
                selected.append(idx)
                grid.setdefault((gx, gy, gz), []).append(idx)
    return np.sort(np.asarray(selected, dtype=int))


"""Generic A-F composite publication figure renderer.

Composes multi-panel and multi-layer figures from offline Fluent exports
(``fluent_viz_worker.py extract`` ``.npz`` surfaces, MCP-exported 2D ``.json``
surfaces, existing rendered 3D/stack PNGs, and CSV/JSON curve tables).
Emits ``manifest.json`` and ``render-receipt.json`` compatible with
``.omp/skills/fluent-sim-flow/scripts/figure_qc.py manifest``.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

import matplotlib
matplotlib.use("Agg")
from matplotlib.cm import ScalarMappable
from matplotlib.collections import LineCollection
from matplotlib.colors import BoundaryNorm, LinearSegmentedColormap, LogNorm, Normalize, SymLogNorm, TwoSlopeNorm
import matplotlib.image as mpimg
from matplotlib.patches import Rectangle
import matplotlib.pyplot as plt
from matplotlib.ticker import FormatStrFormatter, MaxNLocator
import matplotlib.tri as tri
import numpy as np

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from _viz_common import (  # noqa: E402
    UNIT_ALIASES as _UNIT_ALIASES,
    area_weighted_cell_to_point as _area_weighted_cell_to_point,
    build_gif_palette_image as _build_gif_palette_image,
    canonical_unit as _canonical_unit,
    count_duplicate_vertices as _count_duplicate_vertices,
    fast_triangulate_faces as _fast_triangulate_faces,
    reject_banned_cmap as _reject_banned_cmap,
    spatial_poisson_subsample as _spatial_poisson_subsample,
    weld_vertex_indices as _weld_vertex_indices,
)
from _figkit import (  # noqa: E402
    ARCHETYPES,
    JOURNAL_PRESETS,
    MM_PER_INCH,
    apply_theme_to_recipe,
    draw_annotation_layer,
    draw_callout_connectors,
    draw_highlight_boxes,
    draw_table_grid,
    export_captions_md,
    infer_category_from_panels,
    place_smart_clabels,
)

CATEGORIES: dict[str, set[str]] = {
    "A": {"visual"},
    "B": {"curve"},
    "C": {"visual", "image"},
    "D": {"visual", "image", "curve"},
    "E": {"curve"},
    "F": {"visual", "image", "curve"},
}
LAYERS = {"contour", "isoline", "streamline", "vector", "interface", "annotation", "isosurface"}
CURVE_KINDS = {"xy", "scatter", "bar", "histogram", "spectrum"}
SUPPORTED_FORMATS = ("png", "pdf", "eps", "svg", "tiff", "tif")
OKABE_ITO = ("#0072B2", "#D55E00", "#009E73", "#CC79A7", "#E69F00", "#56B4E9", "#000000", "#F0E442")
REDUNDANT_LINESTYLES = ("-", "--", "-.", ":", (0, (5, 1)), (0, (3, 1, 1, 1)))
REDUNDANT_MARKERS = ("o", "s", "^", "D", "v", "P")


def _required(mapping: dict[str, Any], key: str) -> Any:
    value = mapping.get(key)
    if value is None or value == "":
        raise ValueError(f"Missing required {key}")
    return value


def _plane_axes(pts: np.ndarray, plane: str) -> tuple[int, int, str]:
    if plane == "xy":
        return 0, 1, "xy"
    if plane == "xz":
        return 0, 2, "xz"
    if plane == "yz":
        return 1, 2, "yz"
    if plane != "auto":
        raise ValueError(f"Unknown plane {plane!r}; expected auto, xy, xz, or yz")
    spans = pts.max(axis=0) - pts.min(axis=0)
    thinnest = int(np.argmin(spans))
    return {0: (1, 2, "yz"), 1: (0, 2, "xz"), 2: (0, 1, "xy")}[thinnest]


def _get_base_cmap(name: str):
    try:
        return plt.get_cmap(name)
    except ValueError:
        if name.startswith("cmc."):
            try:
                import cmcrameri.cm as cmc  # type: ignore

                attr = name.split(".", 1)[1]
                if hasattr(cmc, attr):
                    return getattr(cmc, attr)
            except ImportError:
                pass
        raise


def _resolve_cmap(name: Any):
    _reject_banned_cmap(name)
    if isinstance(name, str):
        text = name.strip()
        match = re.fullmatch(r"([A-Za-z0-9_.\-]+)\[\s*([0-9.]+)\s*:\s*([0-9.]+)\s*\]", text)
        if match:
            base_name, lo, hi = match.group(1), float(match.group(2)), float(match.group(3))
            if not (0.0 <= lo < hi <= 1.0):
                raise ValueError(f"Invalid colormap slice bounds in {name!r}; expected 0 <= lo < hi <= 1")
            base_cmap = _get_base_cmap(base_name)
            colors = base_cmap(np.linspace(lo, hi, 256))
            return LinearSegmentedColormap.from_list(f"{base_name}_{lo:.2f}_{hi:.2f}", colors, N=256)
        return _get_base_cmap(text)
    return plt.get_cmap(name)


def _format_panel_label(index: int, style_name: str) -> str:
    lower = chr(97 + index)
    upper = chr(65 + index)
    if style_name == "lower":
        return lower
    if style_name == "upper":
        return upper
    if style_name == "paren_upper":
        return f"({upper})"
    return f"({lower})"


def _nice_bounds(lo: float, hi: float, n_intervals: int = 5) -> tuple[float, float, list[float]]:
    """Compute human-friendly rounded bounds and evenly spaced tick values enclosing [lo, hi]."""
    lo_f, hi_f = float(lo), float(hi)
    if not (math.isfinite(lo_f) and math.isfinite(hi_f)) or hi_f <= lo_f:
        return lo_f, hi_f, []
    step = _nice_reference_value((hi_f - lo_f) / max(2, int(n_intervals)))
    if step <= 0.0:
        return lo_f, hi_f, []
    for _ in range(3):
        nice_lo = math.floor(lo_f / step + 1e-9) * step
        if lo_f >= 0.0:
            nice_lo = max(0.0, nice_lo)
        nice_hi = math.ceil(hi_f / step - 1e-9) * step
        if nice_hi <= nice_lo:
            nice_hi = nice_lo + step
        n_steps = int(round((nice_hi - nice_lo) / step))
        if 2 <= n_steps <= 7:
            ticks = [round(nice_lo + i * step, 10) for i in range(n_steps + 1)]
            return round(nice_lo, 10), round(nice_hi, 10), ticks
        step *= 2.0
    return lo_f, hi_f, []


def _build_norm(
    vmin: float,
    vmax: float,
    *,
    scale_mode: str = "linear",
    linthresh: float | None = None,
    linscale: float = 1.0,
    log_eps: float = 1e-12,
    center_zero: bool = False,
    vcenter: float | None = None,
    symmetric_range: bool = True,
    explicit_range: list[float] | tuple[float, float] | None = None,
    nice_range: bool = True,
    discrete_levels: int | None = None,
    boundaries: list[float] | tuple[float, ...] | None = None,
    render_warnings: list[str] | None = None,
) -> Normalize:
    has_explicit = explicit_range is not None and len(explicit_range) == 2
    if has_explicit:
        lo, hi = float(explicit_range[0]), float(explicit_range[1])
    else:
        lo, hi = float(vmin), float(vmax)
    mode = str(scale_mode or "linear").strip().lower()
    if mode == "log":
        if lo <= 0.0:
            lo = max(float(log_eps), 1e-30)
            _append_warning(render_warnings, "log_norm_clamped_nonpositive")
        if hi <= lo:
            raise ValueError(f"LogNorm requires vmax > vmin > 0, got [{lo}, {hi}]")
        return LogNorm(vmin=lo, vmax=hi)
    if mode == "symlog":
        max_abs = max(abs(lo), abs(hi), 1e-12)
        lt = float(linthresh) if linthresh is not None else max(0.02 * max_abs, 1e-12)
        if lt <= 0.0:
            raise ValueError(f"SymLogNorm linthresh must be positive, got {lt}")
        if not has_explicit and symmetric_range:
            lo, hi = -max_abs, max_abs
        return SymLogNorm(linthresh=lt, linscale=float(linscale), vmin=lo, vmax=hi, base=10)
    if boundaries is not None and len(boundaries) >= 2:
        b_arr = np.asarray([float(v) for v in boundaries], dtype=float)
        if np.any(np.diff(b_arr) <= 0.0):
            raise ValueError(f"boundaries must be strictly increasing, got {boundaries!r}")
        return BoundaryNorm(b_arr, ncolors=256, clip=False)
    if center_zero or vcenter is not None:
        vc = 0.0 if vcenter is None else float(vcenter)
        if not has_explicit and symmetric_range:
            half = max(abs(lo - vc), abs(hi - vc), 1e-12)
            if nice_range and half > 0.0:
                half = _nice_bounds(0.0, half, n_intervals=3)[1]
            lo, hi = vc - half, vc + half
        elif not has_explicit and nice_range and hi > lo:
            lo, hi, _ = _nice_bounds(lo, hi)
        if discrete_levels is not None and int(discrete_levels) >= 2 and hi > lo:
            b_arr = np.linspace(lo, hi, int(discrete_levels) + 1)
            return BoundaryNorm(b_arr, ncolors=256, clip=False)
        if lo < vc < hi:
            return TwoSlopeNorm(vmin=lo, vcenter=vc, vmax=hi)
        _append_warning(render_warnings, "center_zero_outside_data_range")
    elif not has_explicit and nice_range and hi > lo:
        lo, hi, _ = _nice_bounds(lo, hi)
    if discrete_levels is not None and int(discrete_levels) >= 2 and hi > lo:
        b_arr = np.linspace(lo, hi, int(discrete_levels) + 1)
        return BoundaryNorm(b_arr, ncolors=256, clip=False)
    return Normalize(lo, hi)


def _contour_levels_for_norm(norm: Normalize, vmin: float, vmax: float, n_levels: int) -> np.ndarray:
    """Compute monotonic contour levels matching linear, BoundaryNorm, LogNorm, or SymLogNorm."""
    if isinstance(norm, BoundaryNorm):
        return np.asarray(norm.boundaries, dtype=float)
    n = max(2, int(n_levels))
    if isinstance(norm, LogNorm):
        return np.geomspace(max(vmin, 1e-30), vmax, n)
    if isinstance(norm, SymLogNorm):
        lt = float(norm.linthresh)
        parts: list[np.ndarray] = []
        if vmin < -lt:
            parts.append(-np.geomspace(abs(vmin), lt, max(2, n // 3), endpoint=False))
        mid_lo, mid_hi = max(vmin, -lt), min(vmax, lt)
        if mid_hi > mid_lo:
            parts.append(np.linspace(mid_lo, mid_hi, max(3, n // 5)))
        if vmax > lt:
            parts.append(np.geomspace(lt, vmax, max(2, n // 3))[1:])
        joined = np.unique(np.concatenate(parts)) if parts else np.linspace(vmin, vmax, n)
        return joined if len(joined) >= 2 else np.linspace(vmin, vmax, n)
    return np.linspace(vmin, vmax, n)


def _nice_reference_value(val: float) -> float:
    """Snap a positive value to a clean 1/2/5 * 10^k reference magnitude."""
    v = float(val)
    if not math.isfinite(v) or v <= 0.0:
        return 1.0
    exp = math.floor(math.log10(v))
    base = 10.0 ** exp
    scaled = v / base
    if scaled >= 7.5:
        return 10.0 * base
    if scaled >= 3.5:
        return 5.0 * base
    if scaled >= 1.5:
        return 2.0 * base
    return 1.0 * base


def _min_distance_to_points(pts: np.ndarray, ref_pts: np.ndarray) -> np.ndarray:
    """Return Euclidean distance from each 2D point in pts to nearest point in ref_pts."""
    try:
        from scipy.spatial import cKDTree  # type: ignore

        return np.asarray(cKDTree(ref_pts).query(pts)[0], dtype=float)
    except ImportError:
        dists = np.linalg.norm(pts[:, None, :] - ref_pts[None, :, :], axis=-1)
        return np.asarray(dists.min(axis=1), dtype=float)


def _triangulate_pyvista(pts_3d: np.ndarray, flat_faces: np.ndarray):
    try:
        import pyvista as pv
    except ImportError as exc:
        raise RuntimeError("pyvista is required to triangulate surface faces") from exc
    poly = pv.PolyData(pts_3d, faces=flat_faces)
    tri_poly = poly.triangulate()
    triangles = np.asarray(tri_poly.faces, dtype=int).reshape(-1, 4)[:, 1:]
    return poly, triangles


def _load_npz_surface(path: Path, plane: str) -> dict[str, Any]:
    with np.load(path) as handle:
        files = set(handle.files)
        if "vertices" not in files or "connectivity" not in files:
            raise ValueError(f"NPZ surface missing vertices/connectivity: {path}")
        pts = np.asarray(handle["vertices"], dtype=float).reshape(-1, 3)
        if pts.size == 0 or not np.isfinite(pts).all():
            raise ValueError(f"Invalid 3D vertices in {path}")
        flat = np.asarray(handle["connectivity"], dtype=int)
        ix, iy, resolved_plane = _plane_axes(pts, plane)
        xy = pts[:, [ix, iy]]
        triangles, n_cells = _fast_triangulate_faces(pts, flat)
        n_pts = len(pts)
        fields: dict[str, np.ndarray] = {}
        interpolated = False
        for name in files - {"vertices", "connectivity"}:
            arr = np.asarray(handle[name])
            if not np.issubdtype(arr.dtype, np.number):
                continue
            if arr.ndim == 2 and arr.shape[1] == 3 and arr.shape[0] in (n_pts, n_cells):
                vec = arr.astype(float)
                if arr.shape[0] == n_cells and n_cells != n_pts:
                    vec = _area_weighted_cell_to_point(pts, flat, vec)
                    interpolated = True
                if not np.isfinite(vec).all():
                    raise ValueError(f"Nonfinite vector {name}: {path}")
                in_plane_mag = np.hypot(vec[:, ix], vec[:, iy])
                fields[f"{name}_u"] = vec[:, ix]
                fields[f"{name}_v"] = vec[:, iy]
                fields[f"{name}_mag"] = np.linalg.norm(vec, axis=1)
                fields[f"{name}_in_plane_mag"] = in_plane_mag
                if name == "vectors":
                    fields["u"] = vec[:, ix]
                    fields["v"] = vec[:, iy]
                    fields["magnitude"] = fields[f"{name}_mag"]
                    fields["in_plane_magnitude"] = in_plane_mag
            elif arr.ndim == 1 and len(arr) in (n_pts, n_cells):
                vals = arr.astype(float)
                if len(vals) == n_cells and n_cells != n_pts:
                    vals = _area_weighted_cell_to_point(pts, flat, vals)
                    interpolated = True
                if not np.isfinite(vals).all():
                    raise ValueError(f"Nonfinite field {name}: {path}")
                fields[name] = vals
    return {
        "xy": xy,
        "triangles": triangles,
        "fields": fields,
        "surface": path.stem,
        "plane": resolved_plane,
        "duplicate_vertices": _count_duplicate_vertices(pts),
        "interpolation": "area-weighted-cell-to-point" if interpolated else "nodal",
    }


def _load_json_surface(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    xy = np.asarray(_required(data, "xy"), dtype=float)
    if xy.ndim != 2 or xy.shape[1] != 2 or not np.isfinite(xy).all():
        raise ValueError(f"Invalid 2D coordinates: {path}")
    flat = np.asarray(_required(data, "faces"), dtype=int)
    pos = 0
    count_faces = 0
    while pos < len(flat):
        count = int(flat[pos])
        if count < 3 or pos + count >= len(flat):
            raise ValueError(f"Invalid face connectivity: {path}")
        face = flat[pos + 1:pos + count + 1]
        if face.min() < 0 or face.max() >= len(xy):
            raise ValueError(f"Face index outside vertices: {path}")
        pos += count + 1
        count_faces += 1
    if not count_faces:
        raise ValueError(f"No faces: {path}")
    points = np.column_stack((xy, np.zeros(len(xy))))
    triangles, _ = _fast_triangulate_faces(points, flat)
    fields: dict[str, np.ndarray] = {}
    for name, value in data.items():
        if name in {"xy", "faces", "surface", "source"}:
            continue
        array = np.asarray(value)
        if array.ndim == 1 and len(array) == len(xy) and np.issubdtype(array.dtype, np.number):
            fields[name] = array.astype(float)
            if not np.isfinite(fields[name]).all():
                raise ValueError(f"Nonfinite field {name}: {path}")
    if "u" in fields and "v" in fields and "in_plane_magnitude" not in fields:
        fields["in_plane_magnitude"] = np.hypot(fields["u"], fields["v"])
    return {"xy": xy, "triangles": triangles, "fields": fields, "surface": data.get("surface"), "plane": "xy"}


def load_surface(
    path: Path,
    *,
    plane: str = "auto",
    cache: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Load and triangulate a .npz or .json surface once per (path, plane)."""
    resolved = path.resolve()
    key = (str(resolved), plane)
    if cache is not None and key in cache:
        return cache[key]
    if not resolved.is_file():
        raise FileNotFoundError(f"Surface data does not exist: {resolved}")
    if resolved.suffix.lower() == ".npz":
        loaded = _load_npz_surface(resolved, plane)
    else:
        loaded = _load_json_surface(resolved)
    if cache is not None:
        cache[key] = loaded
    return loaded


def _field(surface: dict[str, Any], name: str) -> np.ndarray:
    if name not in surface["fields"]:
        raise ValueError(f"Field {name!r} unavailable; found {sorted(surface['fields'])}")
    return surface["fields"][name]


def _read_curve_data(series: dict[str, Any], base: Path) -> tuple[np.ndarray, np.ndarray, list[str] | None]:
    path = (base / _required(series, "data")).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    kind = series.get("type", "xy")
    if kind not in CURVE_KINDS:
        raise ValueError(f"Unknown curve type {kind}")
    need_x = kind != "histogram"
    x_col = str(series.get("x_col") or series.get("x") or "x")
    y_col = str(series.get("y_col") or series.get("y") or "y")
    x_labels: list[str] | None = None
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        cols = payload.get("columns", payload) if isinstance(payload, dict) else None
        if cols is not None:
            ys = np.asarray(cols[y_col], dtype=float)
            if not need_x:
                xs = np.empty(0, dtype=float)
            else:
                raw_x = list(cols[x_col])
                try:
                    xs = np.asarray([float(v) for v in raw_x], dtype=float)
                except (TypeError, ValueError):
                    if kind != "bar":
                        raise
                    x_labels = [str(v) for v in raw_x]
                    xs = np.arange(len(x_labels), dtype=float)
        elif isinstance(payload, list) and not need_x:
            ys = np.asarray(payload, dtype=float)
            xs = np.empty(0, dtype=float)
        else:
            raise ValueError(f"Unsupported JSON curve payload: {path}")
    else:
        with path.open(newline="", encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        if not rows:
            raise ValueError(f"Empty curve table: {path}")
        ys = np.asarray([float(r[y_col]) for r in rows], dtype=float)
        if not need_x:
            xs = np.empty(0, dtype=float)
        else:
            raw_x = [r[x_col] for r in rows]
            try:
                xs = np.asarray([float(v) for v in raw_x], dtype=float)
            except (TypeError, ValueError):
                if kind != "bar":
                    raise
                x_labels = [str(v) for v in raw_x]
                xs = np.arange(len(x_labels), dtype=float)
    if ys.size == 0 or not np.isfinite(ys).all() or (need_x and (xs.size != ys.size or not np.isfinite(xs).all())):
        raise ValueError(f"Nonfinite or empty curve data in {path}")
    if kind == "spectrum":
        diffs = np.diff(xs)
        if len(xs) < 4 or np.any(diffs <= 0.0) or not np.allclose(diffs, diffs[0], rtol=1e-4, atol=0.0):
            raise ValueError("Spectrum requires >= 4 evenly spaced strictly increasing time points")
    return xs, ys, x_labels


def _read_curve_series(series: dict[str, Any], base: Path) -> tuple[np.ndarray, np.ndarray]:
    xs, ys, _ = _read_curve_data(series, base)
    return xs, ys


def _read_curve_uncertainty(
    series: dict[str, Any],
    base: Path,
    expected_len: int,
) -> tuple[np.ndarray | None, np.ndarray | None, np.ndarray | None]:
    """Read optional symmetric (yerr_col) or asymmetric (ylow_col, yhigh_col) uncertainty columns."""
    yerr_col = series.get("yerr_col")
    ylow_col = series.get("ylow_col")
    yhigh_col = series.get("yhigh_col")
    if not yerr_col and not (ylow_col and yhigh_col):
        if ylow_col or yhigh_col:
            raise ValueError("Curve series requires both ylow_col and yhigh_col when specifying bounds")
        return None, None, None
    path = (base / _required(series, "data")).resolve()
    if path.suffix.lower() == ".json":
        payload = json.loads(path.read_text(encoding="utf-8"))
        cols = payload.get("columns", payload) if isinstance(payload, dict) else None
        if not isinstance(cols, dict):
            raise ValueError(f"JSON curve uncertainty requires column mapping: {path}")
        if yerr_col:
            yerr = np.asarray(cols[str(yerr_col)], dtype=float)
            ylow = yhigh = None
        else:
            ylow = np.asarray(cols[str(ylow_col)], dtype=float)
            yhigh = np.asarray(cols[str(yhigh_col)], dtype=float)
            yerr = None
    else:
        with path.open(newline="", encoding="utf-8-sig") as stream:
            rows = list(csv.DictReader(stream))
        if yerr_col:
            yerr = np.asarray([float(r[str(yerr_col)]) for r in rows], dtype=float)
            ylow = yhigh = None
        else:
            ylow = np.asarray([float(r[str(ylow_col)]) for r in rows], dtype=float)
            yhigh = np.asarray([float(r[str(yhigh_col)]) for r in rows], dtype=float)
            yerr = None
    for arr in (yerr, ylow, yhigh):
        if arr is not None and (len(arr) != expected_len or not np.isfinite(arr).all()):
            raise ValueError(f"Curve uncertainty length mismatch or nonfinite values in {path}")
    return yerr, ylow, yhigh


def _resolve_output_spec(recipe: dict[str, Any]) -> tuple[list[float], int, list[str]]:
    preset = recipe.get("journal_preset")
    if preset is not None:
        if preset not in JOURNAL_PRESETS:
            raise ValueError(f"Unknown journal_preset {preset!r}")
        dims = list(JOURNAL_PRESETS[preset]["print_inches"])
        dpi = int(JOURNAL_PRESETS[preset]["dpi"])
    else:
        dims = [6.5, 4.5]
        dpi = 600
    if recipe.get("print_inches") is not None:
        raw = recipe["print_inches"]
        if isinstance(raw, list) and len(raw) == 2:
            dims = [float(raw[0]), float(raw[1])]
        else:
            w = float(raw)
            dims = [w, w * 0.7]
    elif recipe.get("figsize") is not None:
        raw_fs = recipe["figsize"]
        dims = [float(raw_fs[0]), float(raw_fs[1])]
    if recipe.get("dpi") is not None:
        dpi = int(recipe["dpi"])
    if dpi <= 0 or dims[0] <= 0 or dims[1] <= 0:
        raise ValueError("Invalid print dimensions or dpi")
    formats = list(recipe.get("formats") or [Path(_required(recipe, "output")).suffix.lstrip(".").lower() or "png"])
    if any(fmt not in SUPPORTED_FORMATS for fmt in formats):
        raise ValueError(f"formats must be subset of {SUPPORTED_FORMATS}")
    return dims, dpi, list(dict.fromkeys(formats))


def validate_recipe(
    recipe: dict[str, Any],
    base: Path,
    *,
    cache: dict[tuple[str, str], dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Validate category, sources, overlay consistency, shared units, and curve inputs."""
    model = recipe.get("output_model", "drawn")
    if model != "drawn":
        raise ValueError("figure_composer renders drawn figures only; native uses Fluent GUI and screenshot")
    panels = _required(recipe, "panels")
    if not isinstance(panels, list) or not panels:
        raise ValueError("panels must be a nonempty list")
    archetype = recipe.get("archetype")
    if archetype is not None and str(archetype) not in ARCHETYPES:
        raise ValueError(f"Unknown archetype {archetype!r}; expected {sorted(ARCHETYPES)}")
    category = recipe.get("category") or infer_category_from_panels(panels)
    if category not in CATEGORIES:
        raise ValueError(f"Unknown category {category}")
    source = recipe.get("source")
    if source is not None:
        for key in ("case", "data"):
            if key in source and not (base / source[key]).resolve().is_file() and not Path(source[key]).is_file():
                raise FileNotFoundError(f"Source {key} does not exist: {source[key]}")

    kinds = [p.get("kind") for p in panels]
    if any(k not in CATEGORIES[category] for k in kinds):
        raise ValueError(f"Panel kinds {kinds} incompatible with category {category}")
    if recipe.get("category"):
        if category in {"A", "B"} and len(panels) != 1:
            raise ValueError(f"Category {category} requires one panel")
        if category in {"C", "E"} and len(panels) < 2:
            raise ValueError(f"Category {category} requires multiple panels")
        if category == "D" and not (any(k in {"visual", "image"} for k in kinds) and "curve" in kinds):
            raise ValueError("Category D requires at least one visual/image panel and one curve panel")
        if category == "F" and (not recipe.get("analysis_purpose") or len(panels) < 2):
            raise ValueError("Category F requires analysis_purpose and at least two panels")

    shared_units: dict[str, set[str]] = {}
    vector_scales: list[float | None] = []
    for panel in panels:
        panel_source = panel.get("source", source)
        if panel["kind"] == "visual":
            _required(panel, "time")
            _required(panel, "region")
            layers = _required(panel, "layers")
            surface_layers = [x for x in layers if x["type"] != "annotation"]
            if not surface_layers:
                raise ValueError("Visual panel has no field layer")
            first = None
            first_surface_name = None
            for layer in surface_layers:
                if layer["type"] not in LAYERS:
                    raise ValueError(f"Unknown layer {layer['type']}")
                if layer["type"] == "isosurface":
                    raise ValueError("2D composer cannot render a volumetric isosurface; use 3D PyVista / render_case_figure")
                plane = layer.get("plane", panel.get("plane", "auto"))
                current = load_surface((base / _required(layer, "data")).resolve(), plane=plane, cache=cache)
                if first is None:
                    first = current
                    first_surface_name = layer.get("surface", current.get("surface"))
                else:
                    cur_surface_name = layer.get("surface", current.get("surface"))
                    if (
                        current["xy"].shape != first["xy"].shape
                        or not np.allclose(current["xy"], first["xy"], atol=1e-6, rtol=0)
                        or (first_surface_name and cur_surface_name and cur_surface_name != first_surface_name)
                    ):
                        raise ValueError("Overlay coordinates or surface differ; combination stopped")
                if layer.get("time", panel["time"]) != panel["time"] or layer.get("region", panel["region"]) != panel["region"]:
                    raise ValueError("Overlay time or region differs; combination stopped")
                if layer.get("source", panel_source) != panel_source:
                    raise ValueError("Overlay source case/data differs; combination stopped")
                if layer.get("coordinate_system", panel.get("coordinate_system", "global")) != panel.get("coordinate_system", "global"):
                    raise ValueError("Overlay coordinate systems differ; combination stopped")
                if layer["type"] in {"contour", "isoline", "interface"}:
                    field_name = _required(layer, "field")
                    _field(current, field_name)
                    if layer["type"] == "contour":
                        shared_units.setdefault(field_name, set()).add(_canonical_unit(layer.get("unit")))
                elif layer["type"] in {"vector", "streamline"}:
                    _field(current, layer.get("u", "u"))
                    _field(current, layer.get("v", "v"))
                    if layer.get("color_by"):
                        c_field = layer["color_by"]
                        _field(current, c_field)
                        if layer["type"] == "vector":
                            shared_units.setdefault(c_field, set()).add(_canonical_unit(layer.get("unit")))
                    if layer["type"] == "vector":
                        angles = str(layer.get("angles", "xy"))
                        if angles == "uv" and (panel.get("invert_x") or panel.get("invert_y")):
                            raise ValueError("vector layer with angles='uv' is forbidden when invert_x/invert_y is enabled; use angles='xy'")
                        vector_scales.append(float(layer["scale"]) if layer.get("scale") is not None else None)
        elif panel["kind"] == "image":
            img_path = (base / _required(panel, "path")).resolve()
            if not img_path.is_file() or img_path.stat().st_size <= 0:
                raise FileNotFoundError(f"Image panel file missing or empty: {img_path}")
            cb = panel.get("colorbar")
            if cb is not None:
                c_field = _required(cb, "field")
                rng = _required(cb, "range")
                if not isinstance(rng, (list, tuple)) or len(rng) != 2 or not all(
                    isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in rng
                ) or float(rng[0]) >= float(rng[1]):
                    raise ValueError(f"image.colorbar.range must be [min, max] with min < max, got {rng!r}")
                shared_units.setdefault(str(c_field), set()).add(_canonical_unit(cb.get("unit")))
        elif panel["kind"] == "curve":
            if not panel.get("series"):
                raise ValueError("Curve panel has no series")
            for series in panel["series"]:
                _, ys = _read_curve_series(series, base)
                _read_curve_uncertainty(series, base, len(ys))
                if series.get("derived") and not str(series.get("definition") or "").strip():
                    raise ValueError("Derived series requires a calculation definition")

    if recipe.get("style", {}).get("shared_colorbar", True):
        for field_name, units in shared_units.items():
            if len(units) > 1:
                raise ValueError(f"Incompatible or mixed units for shared colorbar on {field_name!r}: {sorted(units)}")
    if recipe.get("style", {}).get("shared_vector_scale", True) and len(vector_scales) >= 2:
        explicit_scales = [s for s in vector_scales if s is not None]
        if explicit_scales and (
            len(explicit_scales) != len(vector_scales)
            or any(abs(s - explicit_scales[0]) > 1e-9 for s in explicit_scales)
        ):
            raise ValueError("Conflicting or partial explicit vector scale with shared_vector_scale=True")
    return panels


def infer_layout(count: int, request: dict[str, Any] | None = None) -> tuple[int, int, list[float] | None]:
    request = request or {}
    if request.get("rows") and request.get("cols"):
        rows, cols = int(request["rows"]), int(request["cols"])
    else:
        cols = 1 if count == 1 else (2 if count in {2, 4} else 3)
        rows = (count + cols - 1) // cols
    if rows * cols < count:
        raise ValueError("Layout has fewer slots than panels")
    ratios = request.get("width_ratios")
    if ratios and len(ratios) != cols:
        raise ValueError("width_ratios length must equal columns")
    h_ratios = request.get("height_ratios")
    if h_ratios and len(h_ratios) != rows:
        raise ValueError("height_ratios length must equal rows")
    return rows, cols, ratios


def _spatial_2d_subsample(x: np.ndarray, y: np.ndarray, stride: float) -> np.ndarray:
    """Deterministic Poisson-disk greedy thinning enforcing pairwise distance >= stride."""
    return _spatial_poisson_subsample(np.column_stack((x, y)), stride)


def _cached_boundary_bundle(surface: dict[str, Any], xy_plot: np.ndarray) -> tuple[np.ndarray, np.ndarray, Any]:
    """Lazily compute and cache boundary edges, unique boundary points, and cKDTree per surface."""
    b_edges = surface.get("_boundary_edges")
    if b_edges is None:
        b_edges = _boundary_edges(surface["triangles"], surface["xy"])
        surface["_boundary_edges"] = b_edges
    if b_edges.size == 0:
        return b_edges, np.empty((0, 2), dtype=float), None
    b_node_ids = surface.get("_boundary_node_ids")
    if b_node_ids is None:
        b_node_ids = np.unique(b_edges)
        surface["_boundary_node_ids"] = b_node_ids
    b_pts = xy_plot[b_node_ids]
    same_xy = xy_plot is surface["xy"]
    if same_xy:
        b_tree = surface.get("_boundary_tree")
        if b_tree is None:
            try:
                from scipy.spatial import cKDTree  # type: ignore

                b_tree = cKDTree(b_pts)
                surface["_boundary_tree"] = b_tree
            except ImportError:
                b_tree = None
        return b_edges, b_pts, b_tree
    try:
        from scipy.spatial import cKDTree  # type: ignore

        b_tree = cKDTree(b_pts)
    except ImportError:
        b_tree = None
    return b_edges, b_pts, b_tree


def _boundary_edges(triangles: np.ndarray, xy: np.ndarray | None = None) -> np.ndarray:
    """Return undirected triangle boundary edges after optional coincident-vertex welding."""
    if triangles.size == 0:
        return np.empty((0, 2), dtype=np.int64)
    if xy is not None:
        remap = _weld_vertex_indices(xy)
        first_orig = np.zeros(int(remap.max()) + 1, dtype=np.int64)
        for orig_idx in range(len(remap) - 1, -1, -1):
            first_orig[remap[orig_idx]] = orig_idx
        tri_idx = remap[triangles]
        edges = np.vstack((tri_idx[:, [0, 1]], tri_idx[:, [1, 2]], tri_idx[:, [2, 0]]))
        edges = np.sort(edges, axis=1)
        uniq, counts = np.unique(edges, axis=0, return_counts=True)
        return first_orig[uniq[counts == 1]]
    edges = np.vstack((triangles[:, [0, 1]], triangles[:, [1, 2]], triangles[:, [2, 0]]))
    edges = np.sort(edges, axis=1)
    uniq, counts = np.unique(edges, axis=0, return_counts=True)
    return uniq[counts == 1]


def _quadrant_mean_vectors(
    x: np.ndarray,
    y: np.ndarray,
    u_arr: np.ndarray,
    v_arr: np.ndarray,
    *,
    invert_x: bool,
    invert_y: bool,
) -> dict[str, dict[str, Any]]:
    """Compute mean data-space and screen-space vector direction in outer quadrants."""
    x_mid = 0.5 * (float(x.min()) + float(x.max()))
    y_mid = 0.5 * (float(y.min()) + float(y.max()))
    hx = max(0.5 * (float(x.max()) - float(x.min())), 1e-12)
    hy = max(0.5 * (float(y.max()) - float(y.min())), 1e-12)
    sectors = {
        "left": (x < x_mid - 0.35 * hx) & (np.abs(y - y_mid) < 0.45 * hy),
        "right": (x > x_mid + 0.35 * hx) & (np.abs(y - y_mid) < 0.45 * hy),
        "bottom": (y < y_mid - 0.35 * hy) & (np.abs(x - x_mid) < 0.45 * hx),
        "top": (y > y_mid + 0.35 * hy) & (np.abs(x - x_mid) < 0.45 * hx),
    }
    out: dict[str, dict[str, Any]] = {}
    for name, mask in sectors.items():
        if not np.any(mask):
            continue
        mu = float(u_arr[mask].mean())
        mv = float(v_arr[mask].mean())
        out[name] = {
            "count": int(mask.sum()),
            "mean_u": round(mu, 4),
            "mean_v": round(mv, 4),
            "screen_dx": round(-mu if invert_x else mu, 4),
            "screen_dy": round(-mv if invert_y else mv, 4),
        }
    return out


def _append_warning(warnings_list: list[str] | None, code: str) -> None:
    if warnings_list is not None and code not in warnings_list:
        warnings_list.append(code)


def _apply_coord_transform(xy: np.ndarray, scale_spec: Any, origin_spec: Any) -> np.ndarray:
    """Scale and shift 2D coordinates for dimensionless visualization without altering source arrays."""
    if scale_spec is None:
        sx, sy = 1.0, 1.0
    elif isinstance(scale_spec, (list, tuple)) and len(scale_spec) == 2:
        sx, sy = float(scale_spec[0]), float(scale_spec[1])
    else:
        sx = sy = float(scale_spec)
    if not (math.isfinite(sx) and math.isfinite(sy) and sx > 0.0 and sy > 0.0):
        raise ValueError(f"coord_scale must be positive finite, got {scale_spec!r}")
    if origin_spec is None:
        ox, oy = 0.0, 0.0
    elif isinstance(origin_spec, (list, tuple)) and len(origin_spec) == 2:
        ox, oy = float(origin_spec[0]), float(origin_spec[1])
    else:
        raise ValueError(f"coord_origin must be [ox, oy], got {origin_spec!r}")
    if sx == 1.0 and sy == 1.0 and ox == 0.0 and oy == 0.0:
        return xy
    return np.column_stack(((xy[:, 0] - ox) / sx, (xy[:, 1] - oy) / sy))


def _check_linewidth(raw_lw: Any, default: float, render_warnings: list[str] | None) -> float:
    lw = float(default if raw_lw is None else raw_lw)
    if lw < 0.5:
        _append_warning(render_warnings, "thin_linewidth_below_0_5pt")
    return lw


def _draw_visual_insets(
    ax,
    panel: dict[str, Any],
    rendered_layers: list[dict[str, Any]],
    first_xy_plot: np.ndarray | None,
    first_triangles: np.ndarray | None,
    render_warnings: list[str] | None,
) -> list[tuple[str, Any]]:
    """Render zoomed visual insets replaying parent layers and draw zoom connector frames."""
    inset_artists: list[tuple[str, Any]] = []
    for idx_in, spec in enumerate(panel.get("insets") or []):
        xlim = _required(spec, "xlim")
        ylim = _required(spec, "ylim")
        if len(xlim) != 2 or len(ylim) != 2:
            raise ValueError(f"Inset xlim/ylim must be 2-element pairs, got {xlim!r}, {ylim!r}")
        bounds = list(spec.get("bounds", [0.58, 0.58, 0.38, 0.38]))
        axins = ax.inset_axes(bounds)
        axins.set_facecolor(str(spec.get("facecolor", "white")))
        axins.set_zorder(6)
        for item in rendered_layers:
            kind = item["kind"]
            mesh = item["mesh"]
            if kind == "contour":
                if item["render_mode"] == "tripcolor" or item["vmax"] <= item["vmin"]:
                    f_clip = np.clip(item["field"], item["vmin"], item["vmax"]) if isinstance(item["norm"], LogNorm) else item["field"]
                    art = axins.tripcolor(mesh, f_clip, shading="gouraud", cmap=item["cmap"], norm=item["norm"])
                else:
                    art = axins.tricontourf(
                        mesh,
                        np.clip(item["field"], item["vmin"], item["vmax"]),
                        levels=item["levels"],
                        cmap=item["cmap"],
                        norm=item["norm"],
                        extend="both",
                    )
                if item["rasterized"]:
                    art.set_rasterized(True)
            elif kind in {"isoline", "interface"}:
                axins.tricontour(
                    mesh,
                    item["field"],
                    levels=item["levels"],
                    colors=item["color"],
                    linewidths=item["linewidth"],
                    alpha=item["alpha"],
                )
            elif kind == "vector":
                axins.quiver(*item["quiver_args"], **item["quiver_kw"])
        if first_xy_plot is not None and first_triangles is not None and panel.get("outline", True):
            b_edges = _boundary_edges(first_triangles, first_xy_plot)
            if b_edges.size:
                axins.add_collection(
                    LineCollection(
                        first_xy_plot[b_edges],
                        colors=panel.get("outline_color", "#222222"),
                        linewidths=max(0.5, float(panel.get("outline_lw", 0.9))),
                        zorder=4,
                    )
                )
        axins.set_xlim(float(xlim[0]), float(xlim[1]))
        axins.set_ylim(float(ylim[0]), float(ylim[1]))
        axins.set_aspect("equal", adjustable="box")
        if panel.get("invert_x"):
            axins.invert_xaxis()
        if panel.get("invert_y"):
            axins.invert_yaxis()
        if not spec.get("show_ticks", False):
            axins.tick_params(which="both", bottom=False, top=False, left=False, right=False, labelbottom=False, labelleft=False)
        else:
            axins.tick_params(labelsize=6.5, length=2.2, width=0.55)
        ec = str(spec.get("ec", "#111111"))
        lw = _check_linewidth(spec.get("lw"), 0.9, render_warnings)
        for sp in axins.spines.values():
            sp.set_edgecolor(ec)
            sp.set_linewidth(lw)
        if spec.get("title"):
            t_art = axins.set_title(str(spec["title"]), fontsize=7.0, pad=2.0)
            inset_artists.append((f"inset_{idx_in}_title", t_art))
        if (
            not spec.get("allow_domain_overlap", False)
            and 0.0 <= float(bounds[0]) < 1.0
            and 0.0 <= float(bounds[1]) < 1.0
            and float(bounds[0]) + float(bounds[2]) <= 1.0
            and float(bounds[1]) + float(bounds[3]) <= 1.0
        ):
            _append_warning(render_warnings, "inset_overlaps_visual_domain")
        ax_xlim = ax.get_xlim()
        ax_ylim = ax.get_ylim()
        rx = (0.5 * (float(xlim[0]) + float(xlim[1])) - ax_xlim[0]) / (ax_xlim[1] - ax_xlim[0] or 1.0)
        ry = (0.5 * (float(ylim[0]) + float(ylim[1])) - ax_ylim[0]) / (ax_ylim[1] - ax_ylim[0] or 1.0)
        ix = float(bounds[0]) + 0.5 * float(bounds[2])
        iy = float(bounds[1]) + 0.5 * float(bounds[3])
        # Compute display-space outer tangent corners; BboxConnector decouples axins corner (loc1)
        # from data-inverted ROI TransformedBbox corner (loc2) so lines never cross under invert_x/invert_y.
        inv_x, inv_y = bool(panel.get("invert_x")), bool(panel.get("invert_y"))
        diag_neg = (ix - rx) * (iy - ry) < 0.0
        screen_locs = (1, 3) if diag_neg else (2, 4)
        _flip_x = {1: 2, 2: 1, 3: 4, 4: 3}
        _flip_y = {1: 4, 4: 1, 2: 3, 3: 2}
        from matplotlib.transforms import TransformedBbox
        from mpl_toolkits.axes_grid1.inset_locator import BboxConnector, BboxPatch

        roi_bbox = TransformedBbox(axins.viewLim, ax.transData)
        ax.add_patch(BboxPatch(roi_bbox, fc="none", ec=ec, lw=lw, zorder=5))
        for s_loc in screen_locs:
            d_loc = _flip_x[s_loc] if inv_x else s_loc
            d_loc = _flip_y[d_loc] if inv_y else d_loc
            conn = BboxConnector(axins.bbox, roi_bbox, loc1=s_loc, loc2=d_loc, ec=ec, lw=lw, zorder=5)
            conn.set_clip_on(False)
            ax.add_patch(conn)
            inset_artists.append((f"inset_{idx_in}_conn_{s_loc}", conn))
    return inset_artists


def _detect_layout_overlaps(fig, named_artists: list[tuple[str, Any]]) -> list[dict[str, str]]:
    """Measure display-space bounding boxes after draw() and report colliding pairs."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    boxes: list[tuple[str, tuple[float, float, float, float]]] = []
    margin = 1.5
    for name, artist in named_artists:
        if artist is None:
            continue
        try:
            if hasattr(artist, "get_text") and not str(artist.get_text() or "").strip():
                continue
            bbox = artist.get_window_extent(renderer)
        except Exception:
            continue
        x0, y0, x1, y1 = float(bbox.x0) + margin, float(bbox.y0) + margin, float(bbox.x1) - margin, float(bbox.y1) - margin
        if x1 > x0 and y1 > y0:
            boxes.append((name, (x0, y0, x1, y1)))
    overlaps: list[dict[str, str]] = []
    for i in range(len(boxes)):
        na, (ax0, ay0, ax1, ay1) = boxes[i]
        for j in range(i + 1, len(boxes)):
            nb, (bx0, by0, bx1, by1) = boxes[j]
            if min(ax1, bx1) > max(ax0, bx0) and min(ay1, by1) > max(ay0, by0):
                overlaps.append({"a": na, "b": nb})
    return overlaps


def _cbar_key(field_name: str, unit: Any, layer: dict[str, Any], panel: dict[str, Any]) -> tuple[str, str, str]:
    grp = str(layer.get("colorbar_group") or panel.get("colorbar_group") or "")
    return (str(field_name), _canonical_unit(unit), grp)


def _draw_visual(
    ax,
    panel: dict[str, Any],
    base: Path,
    style: dict[str, Any],
    norms: dict,
    cache: dict,
    *,
    shared_vector_scale: float | None = None,
    vector_audits: list[dict[str, Any]] | None = None,
    render_warnings: list[str] | None = None,
    is_last_vector_panel: bool = False,
    tracked_artists: list[tuple[str, Any]] | None = None,
    panel_index: int = 0,
) -> list[tuple[tuple[str, str, str], Any, dict[str, Any]]]:
    first_xy_plot = None
    first_triangles = None
    first_surface = None
    last_contour_cmap = None
    last_contour_norm = None
    bars: list[tuple[tuple[str, str, str], Any, dict[str, Any]]] = []
    rendered_layers: list[dict[str, Any]] = []
    for l_idx, layer in enumerate(panel["layers"]):
        kind = layer["type"]
        if kind == "annotation":
            draw_annotation_layer(
                ax,
                layer,
                check_linewidth=lambda raw, default: _check_linewidth(raw, default, render_warnings),
                tracked_artists=tracked_artists,
                panel_index=panel_index,
                layer_index=l_idx,
            )
            continue
        plane = layer.get("plane", panel.get("plane", "auto"))
        data = load_surface((base / layer["data"]).resolve(), plane=plane, cache=cache)
        xy_plot = _apply_coord_transform(
            data["xy"],
            layer.get("coord_scale", panel.get("coord_scale")),
            layer.get("coord_origin", panel.get("coord_origin")),
        )
        if first_xy_plot is None:
            first_xy_plot = xy_plot
            first_triangles = data["triangles"]
            first_surface = data
        x, y = xy_plot.T
        if xy_plot is data["xy"] and "_tri" in data:
            mesh = data["_tri"]
        else:
            mesh = tri.Triangulation(x, y, data["triangles"])
            if xy_plot is data["xy"]:
                data["_tri"] = mesh
        color = layer.get("color", "black")
        if kind == "contour":
            field = _field(data, layer["field"])
            key = _cbar_key(layer["field"], layer.get("unit"), layer, panel)
            norm = norms.get(key) or _build_norm(
                float(field.min()),
                float(field.max()),
                scale_mode=str(layer.get("scale_mode", "linear")),
                linthresh=layer.get("linthresh"),
                linscale=float(layer.get("linscale", 1.0)),
                log_eps=float(layer.get("log_eps", 1e-12)),
                center_zero=bool(layer.get("center_zero", False)),
                vcenter=layer.get("vcenter"),
                symmetric_range=bool(layer.get("symmetric_range", True)),
                explicit_range=layer.get("range"),
                discrete_levels=layer.get("discrete_levels", style.get("discrete_levels")),
                boundaries=layer.get("boundaries", style.get("boundaries")),
                render_warnings=render_warnings,
            )
            raw_cmap = str(layer.get("cmap", style.get("cmap", "viridis"))).strip()
            cmap_obj = _resolve_cmap(raw_cmap)
            vmin, vmax = float(norm.vmin), float(norm.vmax)
            render_mode = str(layer.get("render_mode", "tricontourf"))
            rast = bool(layer.get("rasterize_contours", style.get("rasterize_contours", False)))
            levels_out = None
            if render_mode == "tripcolor" or vmax <= vmin:
                field_p = np.clip(field, vmin, vmax) if isinstance(norm, LogNorm) else field
                artist = ax.tripcolor(mesh, field_p, shading="gouraud", cmap=cmap_obj, norm=norm)
            else:
                levels = layer.get("levels")
                if levels is None:
                    n_levels = max(2, int(layer.get("n_levels", 161)))
                    levels = _contour_levels_for_norm(norm, vmin, vmax, n_levels)
                levels_out = levels
                artist = ax.tricontourf(
                    mesh,
                    np.clip(field, vmin, vmax),
                    levels=levels,
                    cmap=cmap_obj,
                    norm=norm,
                    extend="both",
                )
            if rast:
                artist.set_rasterized(True)
            last_contour_cmap = cmap_obj
            last_contour_norm = norm
            bars.append((key, artist, layer))
            rendered_layers.append({
                "kind": kind, "mesh": mesh, "field": field, "vmin": vmin, "vmax": vmax,
                "norm": norm, "cmap": cmap_obj, "levels": levels_out,
                "render_mode": render_mode, "rasterized": rast,
            })
        elif kind in {"isoline", "interface"}:
            field = _field(data, layer["field"])
            levels = layer.get("levels", [layer.get("level", 0.5)] if kind == "interface" else 10)
            iso_lw = _check_linewidth(layer.get("linewidth"), 0.8, render_warnings)
            iso_alpha = float(layer.get("alpha", 0.85))
            iso_ls = layer.get("linestyle", layer.get("ls", "solid"))
            cs = ax.tricontour(
                mesh,
                field,
                levels=levels,
                colors=color,
                linewidths=iso_lw,
                linestyles=iso_ls,
                alpha=iso_alpha,
            )
            want_clabel = layer["clabel"] if "clabel" in layer else (
                kind == "isoline" and isinstance(levels, (list, tuple, np.ndarray)) and len(levels) <= 8
            )
            if want_clabel:
                _, b_pts, b_tree = _cached_boundary_bundle(data, xy_plot)
                place_smart_clabels(
                    ax,
                    cs,
                    x=x,
                    y=y,
                    boundary_pts=b_pts,
                    boundary_tree=b_tree,
                    layer=layer,
                    panel=panel,
                    bg_cmap=last_contour_cmap,
                    bg_norm=last_contour_norm,
                )
            rendered_layers.append({
                "kind": kind, "mesh": mesh, "field": field, "levels": levels,
                "color": color, "linewidth": iso_lw, "alpha": iso_alpha,
            })
        elif kind == "vector":
            u_arr = _field(data, layer.get("u", "u"))
            v_arr = _field(data, layer.get("v", "v"))
            angles = str(layer.get("angles", "xy"))
            scale_units = str(layer.get("scale_units", "xy"))
            pivot = str(layer.get("pivot", "mid"))
            resolved_scale = float(layer["scale"]) if layer.get("scale") is not None else shared_vector_scale
            quiver_kw: dict[str, Any] = {
                "angles": angles,
                "scale_units": scale_units,
                "pivot": pivot,
                "width": float(layer.get("width", 0.0042)),
                "headwidth": float(layer.get("headwidth", 3.5)),
                "headlength": float(layer.get("headlength", 4.5)),
                "alpha": float(layer.get("alpha", 0.9)),
                "zorder": 3,
            }
            if resolved_scale is not None:
                quiver_kw["scale"] = float(resolved_scale)

            cand_idx = np.arange(len(x), dtype=int)
            crop_margin = float(layer.get("crop_margin", 0.05))
            if panel.get("xlim") is not None:
                xlo, xhi = min(float(panel["xlim"][0]), float(panel["xlim"][1])), max(float(panel["xlim"][0]), float(panel["xlim"][1]))
                cx_pad = max(0.0, crop_margin) * (xhi - xlo)
                cand_idx = cand_idx[(x[cand_idx] >= xlo + cx_pad) & (x[cand_idx] <= xhi - cx_pad)]
            if panel.get("ylim") is not None:
                ylo, yhi = min(float(panel["ylim"][0]), float(panel["ylim"][1])), max(float(panel["ylim"][0]), float(panel["ylim"][1]))
                cy_pad = max(0.0, crop_margin) * (yhi - ylo)
                cand_idx = cand_idx[(y[cand_idx] >= ylo + cy_pad) & (y[cand_idx] <= yhi - cy_pad)]
            margin = float(layer.get("boundary_margin", 0.0))
            if margin > 0.0:
                b_edges, b_pts, b_tree = _cached_boundary_bundle(data, data["xy"])
                if b_edges.size:
                    d_min = (
                        np.asarray(b_tree.query(data["xy"][cand_idx])[0], dtype=float)
                        if b_tree is not None
                        else _min_distance_to_points(data["xy"][cand_idx], b_pts)
                    )
                    cand_idx = cand_idx[d_min >= margin]
                    if cand_idx.size == 0:
                        raise ValueError(f"boundary_margin={margin} removed all vector points on {panel.get('region')}")
            if layer.get("spatial_stride"):
                sub = _spatial_2d_subsample(x[cand_idx], y[cand_idx], float(layer["spatial_stride"]))
                idx = cand_idx[sub]
                sampling_method = "poisson-disk"
            else:
                stride = max(1, int(layer.get("stride", 12)))
                idx = cand_idx[::stride]
                sampling_method = "index-stride"

            color_field = layer.get("color_by")
            if color_field:
                c_arr = _field(data, color_field)
                key = _cbar_key(color_field, layer.get("unit"), layer, panel)
                norm = norms.get(key) or _build_norm(
                    float(c_arr.min()),
                    float(c_arr.max()),
                    center_zero=bool(layer.get("center_zero", False)),
                    vcenter=layer.get("vcenter"),
                    symmetric_range=bool(layer.get("symmetric_range", True)),
                    explicit_range=layer.get("range"),
                    render_warnings=render_warnings,
                )
                raw_cmap = str(layer.get("cmap", style.get("cmap", "viridis"))).strip()
                cmap_obj = _resolve_cmap(raw_cmap)
                artist = ax.quiver(
                    x[idx],
                    y[idx],
                    u_arr[idx],
                    v_arr[idx],
                    c_arr[idx],
                    cmap=cmap_obj,
                    norm=norm,
                    **quiver_kw,
                )
                bars.append((key, artist, layer))

                in_plane_all = np.hypot(u_arr, v_arr)
                med_in_plane = float(np.median(in_plane_all))
                med_color = float(np.median(c_arr))
                bar_lbl = str(layer.get("bar_label") or style.get("bar_label") or color_field).lower()
                if (
                    med_in_plane > 1e-12
                    and (med_color / med_in_plane) > 1.25
                    and not any(tok in bar_lbl for tok in ("3d", "total", "|v|", "magnitude"))
                ):
                    _append_warning(render_warnings, "vector_color_by_exceeds_in_plane_speed_verify_label")
                has_contour_bg = any(other.get("type") == "contour" for other in panel["layers"])
                if not has_contour_bg and raw_cmap.lower() in {"viridis", "plasma", "inferno", "magma", "cividis"}:
                    _append_warning(render_warnings, "bright_cmap_endpoint_on_white_vector_background")
            else:
                quiver_kw["color"] = color
                artist = ax.quiver(x[idx], y[idx], u_arr[idx], v_arr[idx], **quiver_kw)

            qk_cfg = layer.get("quiverkey")
            if qk_cfg is None and style.get("quiverkey", True) and is_last_vector_panel:
                qk_cfg = True
            qk_info: dict[str, Any] | None = None
            if qk_cfg:
                cfg = qk_cfg if isinstance(qk_cfg, dict) else {}
                sample_mags = np.hypot(u_arr[idx], v_arr[idx])
                ref_val = (
                    float(cfg["value"])
                    if cfg.get("value") is not None
                    else _nice_reference_value(float(np.percentile(sample_mags, 75)) if sample_mags.size else 1.0)
                )
                unit_str = _canonical_unit(layer.get("unit"))
                qk_label = str(cfg.get("label") or (f"{ref_val:g} {unit_str}".strip()))
                qk_x, qk_y = float(cfg.get("x", 0.78)), float(cfg.get("y", 0.06))
                qk = ax.quiverkey(
                    artist,
                    qk_x,
                    qk_y,
                    ref_val,
                    qk_label,
                    labelpos="E",
                    coordinates="axes",
                    color=str(cfg.get("color", "#222222")),
                    fontproperties={"size": float(cfg.get("fontsize", 7.5))},
                )
                if tracked_artists is not None:
                    tracked_artists.append((f"panel_{panel_index}_quiverkey", qk))
                qk_info = {"value": ref_val, "label": qk_label, "xy": [qk_x, qk_y]}

            q_replay_args = (
                (x[idx], y[idx], u_arr[idx], v_arr[idx], c_arr[idx])
                if color_field
                else (x[idx], y[idx], u_arr[idx], v_arr[idx])
            )
            q_replay_kw = {
                **quiver_kw,
                **({"cmap": cmap_obj, "norm": norm} if color_field else {"color": color}),
            }
            rendered_layers.append({"kind": "vector", "quiver_args": q_replay_args, "quiver_kw": q_replay_kw})

            if vector_audits is not None:
                in_plane_all = np.hypot(u_arr, v_arr)
                vector_audits.append({
                    "panel_region": str(panel.get("region")),
                    "angles": angles,
                    "scale_units": scale_units,
                    "pivot": pivot,
                    "scale": round(float(resolved_scale), 6) if resolved_scale is not None else None,
                    "invert_x": bool(panel.get("invert_x", False)),
                    "invert_y": bool(panel.get("invert_y", False)),
                    "sampled_count": int(len(idx)),
                    "boundary_margin": margin,
                    "sampling_method": sampling_method,
                    "in_plane_speed_range": [round(float(in_plane_all.min()), 4), round(float(in_plane_all.max()), 4)],
                    "color_by": color_field,
                    "color_by_range": [round(float(c_arr.min()), 4), round(float(c_arr.max()), 4)] if color_field else None,
                    "quiverkey": qk_info,
                    "quadrant_mean_vectors": _quadrant_mean_vectors(
                        x,
                        y,
                        u_arr,
                        v_arr,
                        invert_x=bool(panel.get("invert_x", False)),
                        invert_y=bool(panel.get("invert_y", False)),
                    ),
                })
        elif kind == "streamline":
            u_arr = _field(data, layer.get("u", "u"))
            v_arr = _field(data, layer.get("v", "v"))
            xi = np.linspace(x.min(), x.max(), int(layer.get("resolution", 100)))
            yi = np.linspace(y.min(), y.max(), int(layer.get("resolution", 100)))
            gx, gy = np.meshgrid(xi, yi)
            u_grid = tri.LinearTriInterpolator(mesh, u_arr)(gx, gy)
            v_grid = tri.LinearTriInterpolator(mesh, v_arr)(gx, gy)
            sl = ax.streamplot(
                xi,
                yi,
                u_grid,
                v_grid,
                color=layer.get("color", "#1f2937"),
                density=layer.get("density", 0.72),
                linewidth=_check_linewidth(layer.get("linewidth"), 0.75, render_warnings),
                arrowsize=float(layer.get("arrowsize", 0.65)),
            )
            alpha = float(layer.get("alpha", 0.85))
            sl.lines.set_alpha(alpha)
            if sl.arrows is not None:
                sl.arrows.set_alpha(alpha)

    if first_xy_plot is not None and first_triangles is not None and panel.get("outline", True):
        b_edges, _, _ = (
            _cached_boundary_bundle(first_surface, first_xy_plot)
            if first_surface is not None
            else (_boundary_edges(first_triangles, first_xy_plot), None, None)
        )
        if b_edges.size:
            lc = LineCollection(
                first_xy_plot[b_edges],
                colors=panel.get("outline_color", "#222222"),
                linewidths=_check_linewidth(panel.get("outline_lw"), 0.9, render_warnings),
                zorder=4,
            )
            ax.add_collection(lc)

    ax.set_aspect("equal", adjustable="box")
    axis_mode = str(panel.get("axis_mode") or style.get("axis_mode") or "default").strip().lower()
    if axis_mode == "framed_minimal":
        ax.set_xlabel("")
        ax.set_ylabel("")
        ax.tick_params(which="both", bottom=False, top=False, left=False, right=False, labelbottom=False, labelleft=False)
        frame_col = str(panel.get("frame_color") or style.get("frame_color") or "#B0B7C0")
        frame_lw = _check_linewidth(panel.get("frame_lw", style.get("frame_lw")), 0.6, render_warnings)
        for sp in ax.spines.values():
            sp.set_visible(True)
            sp.set_edgecolor(frame_col)
            sp.set_linewidth(frame_lw)
    elif axis_mode == "left_only":
        ax.set_xlabel("")
        ax.set_ylabel(panel.get("ylabel", "z (m)"))
        ax.tick_params(which="both", bottom=False, top=False, right=False, labelbottom=False, left=True, labelleft=True, direction="out", length=2.8, width=0.65)
        for name, sp in ax.spines.items():
            sp.set_visible(name == "left")
            if name == "left":
                sp.set_edgecolor("#1F2937")
                sp.set_linewidth(0.75)
    elif axis_mode in {"clean", "borderless", "off"}:
        ax.set_xlabel("")
        ax.set_ylabel("")
        ax.tick_params(which="both", bottom=False, top=False, left=False, right=False, labelbottom=False, labelleft=False)
        for sp in ax.spines.values():
            sp.set_visible(False)
    else:
        ax.set(xlabel=panel.get("xlabel", "x"), ylabel=panel.get("ylabel", "y"))
        if axis_mode == "boxed":
            ax.tick_params(which="both", direction="in", top=True, right=True)
    if first_xy_plot is not None:
        xmin, xmax = float(first_xy_plot[:, 0].min()), float(first_xy_plot[:, 0].max())
        ymin, ymax = float(first_xy_plot[:, 1].min()), float(first_xy_plot[:, 1].max())
        pad_fraction = float(panel.get("pad_fraction", 0.03))
        px = (xmax - xmin) * pad_fraction
        py = (ymax - ymin) * pad_fraction
        ax.set_xlim(*(panel["xlim"] if panel.get("xlim") is not None else (xmin - px, xmax + px)))
        ax.set_ylim(*(panel["ylim"] if panel.get("ylim") is not None else (ymin - py, ymax + py)))
    elif panel.get("xlim") is not None or panel.get("ylim") is not None:
        if panel.get("xlim") is not None:
            ax.set_xlim(*panel["xlim"])
        if panel.get("ylim") is not None:
            ax.set_ylim(*panel["ylim"])
    if panel.get("invert_x"):
        ax.invert_xaxis()
    if panel.get("invert_y"):
        ax.invert_yaxis()
    if panel.get("minor_ticks", style.get("minor_ticks", False)):
        ax.minorticks_on()
        ax.tick_params(which="minor", length=2.2, width=0.55)
    if panel.get("hide_ylabel"):
        ax.set_ylabel("")
    if panel.get("hide_yticks"):
        ax.tick_params(labelleft=False)
    if panel.get("hide_xlabel"):
        ax.set_xlabel("")
    if panel.get("hide_xticks"):
        ax.tick_params(labelbottom=False)
    if panel.get("insets"):
        inset_artists = _draw_visual_insets(ax, panel, rendered_layers, first_xy_plot, first_triangles, render_warnings)
        if tracked_artists is not None:
            tracked_artists.extend((f"panel_{panel_index}_{n}", art) for n, art in inset_artists)
    return bars


def _draw_image(
    ax,
    panel: dict[str, Any],
    base: Path,
    style: dict[str, Any] | None = None,
    norms: dict | None = None,
    render_warnings: list[str] | None = None,
    tracked_artists: list[tuple[str, Any]] | None = None,
    panel_index: int = 0,
) -> list[tuple[tuple[str, str, str], Any, dict[str, Any]]]:
    img_path = (base / panel["path"]).resolve()
    arr = mpimg.imread(str(img_path))
    ax.imshow(arr)
    img_axis_mode = str(panel.get("axis_mode") or "off").strip().lower()
    if img_axis_mode == "framed_minimal":
        ax.tick_params(which="both", bottom=False, top=False, left=False, right=False, labelbottom=False, labelleft=False)
        frame_col = str(panel.get("frame_color") or (style or {}).get("frame_color") or "#C0392B")
        frame_lw = _check_linewidth(panel.get("frame_lw", (style or {}).get("frame_lw")), 0.85, render_warnings)
        frame_ls = str(panel.get("frame_ls", "-"))
        for sp in ax.spines.values():
            sp.set_visible(True)
            sp.set_edgecolor(frame_col)
            sp.set_linewidth(frame_lw)
            sp.set_linestyle(frame_ls)
    else:
        ax.axis("off")
    for l_idx, ann in enumerate(panel.get("annotations") or []):
        draw_annotation_layer(
            ax,
            ann,
            check_linewidth=lambda raw, default: _check_linewidth(raw, default, render_warnings),
            tracked_artists=tracked_artists,
            panel_index=panel_index,
            layer_index=l_idx,
        )
    bars: list[tuple[tuple[str, str], Any, dict[str, Any]]] = []
    cb = panel.get("colorbar")
    if cb is not None:
        style = style or {}
        norms = norms or {}
        c_field = str(cb["field"])
        key = _cbar_key(c_field, cb.get("unit"), cb, panel)
        rng = [float(cb["range"][0]), float(cb["range"][1])]
        norm = norms.get(key) or _build_norm(
            rng[0],
            rng[1],
            center_zero=bool(cb.get("center_zero", False)),
            vcenter=cb.get("vcenter"),
            symmetric_range=bool(cb.get("symmetric_range", True)),
            explicit_range=rng,
            discrete_levels=cb.get("discrete_levels", style.get("discrete_levels")),
            boundaries=cb.get("boundaries", style.get("boundaries")),
            render_warnings=render_warnings,
        )
        raw_cmap = str(cb.get("cmap", style.get("cmap", "viridis"))).strip()
        cmap_obj = _resolve_cmap(raw_cmap)
        bars.append((key, ScalarMappable(norm=norm, cmap=cmap_obj), cb))
    return bars


def _draw_curve(
    ax,
    panel: dict[str, Any],
    base: Path,
    style: dict[str, Any] | None = None,
    render_warnings: list[str] | None = None,
) -> None:
    style = style or {}
    loaded = [(*_read_curve_data(series, base), series) for series in panel["series"]]
    hist_items = [(xs, ys, s) for xs, ys, _, s in loaded if s.get("type", "xy") == "histogram"]
    unified_bins = None
    if len(hist_items) >= 2:
        all_vals = np.concatenate([ys for _, ys, _ in hist_items])
        unified_bins = np.histogram_bin_edges(all_vals, bins=int(hist_items[0][2].get("bins", 24)))

    bar_labels: list[str] | None = None
    bar_xs: np.ndarray | None = None
    drew_zero_line = False
    redundant = bool(panel.get("redundant_encoding", style.get("redundant_encoding", False)))
    for s_idx, (xs, ys, x_labels, series) in enumerate(loaded):
        kind = series.get("type", "xy")
        auto_col = OKABE_ITO[s_idx % len(OKABE_ITO)]
        col = series.get("color") or auto_col
        yerr, ylow, yhigh = _read_curve_uncertainty(series, base, len(ys))
        if kind == "histogram":
            if unified_bins is not None:
                fill_kw: dict[str, Any] = {
                    "bins": unified_bins,
                    "histtype": "stepfilled",
                    "alpha": float(series.get("alpha", 0.18)),
                    "label": series.get("label"),
                }
                if series.get("color") or redundant:
                    fill_kw["color"] = col
                _, _, patches = ax.hist(ys, **fill_kw)
                edge_col = series.get("color") or (col if redundant else (*patches[0].get_facecolor()[:3], 1.0))
                ax.hist(
                    ys,
                    bins=unified_bins,
                    histtype="step",
                    linewidth=float(series.get("lw", 1.5)),
                    color=edge_col,
                )
            else:
                hist_kw: dict[str, Any] = {
                    "bins": int(series.get("bins", 20)),
                    "alpha": float(series.get("alpha", 0.72)),
                    "edgecolor": series.get("edgecolor", "white"),
                    "linewidth": 0.5,
                    "label": series.get("label"),
                }
                if series.get("color") or redundant:
                    hist_kw["color"] = col
                ax.hist(ys, **hist_kw)
        elif kind == "scatter":
            sc_kw: dict[str, Any] = {"s": series.get("size", 14), "label": series.get("label")}
            if series.get("color") or redundant:
                sc_kw["color"] = col
            if redundant and not series.get("marker"):
                sc_kw["marker"] = REDUNDANT_MARKERS[s_idx % len(REDUNDANT_MARKERS)]
            elif series.get("marker"):
                sc_kw["marker"] = series["marker"]
            ax.scatter(xs, ys, **sc_kw)
        elif kind == "bar":
            if not drew_zero_line and (float(ys.min()) < 0.0 < float(ys.max()) or panel.get("zero_line", False)):
                ax.axhline(0.0, color="#333333", linewidth=0.8, zorder=1)
                drew_zero_line = True
            bar_kw: dict[str, Any] = {
                "width": float(series.get("width", 0.58)),
                "alpha": float(series.get("alpha", 0.85)),
                "edgecolor": series.get("edgecolor", "#222222"),
                "linewidth": 0.6,
                "label": series.get("label"),
                "zorder": 3,
            }
            if series.get("color"):
                bar_kw["color"] = series["color"]
            elif redundant:
                bar_kw["color"] = col
            rects = ax.bar(xs, ys, **bar_kw)
            if x_labels is not None:
                bar_xs = xs
                bar_labels = x_labels
            if series.get("annotate", panel.get("annotate_bars", False)):
                fmt = str(series.get("annotate_fmt", "{:+.1f}%"))
                span = max(float(ys.max() - ys.min()), 1e-9)
                pad = 0.03 * span
                for rect, val in zip(rects, ys):
                    y_pos = float(val) + pad if val >= 0 else float(val) - pad
                    va = "bottom" if val >= 0 else "top"
                    ax.text(
                        rect.get_x() + rect.get_width() / 2.0,
                        y_pos,
                        fmt.format(float(val)),
                        ha="center",
                        va=va,
                        fontsize=float(series.get("annotate_fontsize", 6.8)),
                        color="#111111",
                    )
        elif kind == "spectrum":
            step = np.diff(xs)
            n = len(ys)
            freq = np.fft.rfftfreq(n, d=float(step[0]))[1:]
            amp = (np.abs(np.fft.rfft(ys - ys.mean())) * 2.0 / n)[1:]
            ax.plot(freq, amp, lw=float(series.get("lw", 1.3)), color=col, label=series.get("label"))
        elif kind == "xy":
            ls_val = series.get("ls") or (REDUNDANT_LINESTYLES[s_idx % len(REDUNDANT_LINESTYLES)] if redundant else "-")
            marker_val = series.get("marker") or (REDUNDANT_MARKERS[s_idx % len(REDUNDANT_MARKERS)] if redundant else None)
            plot_kw: dict[str, Any] = {
                "lw": float(series.get("lw", 1.5)),
                "ls": ls_val,
                "label": series.get("label"),
                "color": series["color"] if series.get("color") else col,
                "zorder": 3,
            }
            if marker_val:
                plot_kw["marker"] = marker_val
                plot_kw["markersize"] = float(series.get("markersize", 4.0 if redundant else 4.5))
                if series.get("markevery") is not None:
                    plot_kw["markevery"] = series["markevery"]
                elif redundant and len(xs) > 15:
                    plot_kw["markevery"] = max(1, len(xs) // 10)
            if series.get("sort_x", False):
                order = np.argsort(xs, kind="stable")
                xs_p, ys_p = xs[order], ys[order]
                yerr_p = yerr[order] if yerr is not None else None
                ylow_p = ylow[order] if ylow is not None else None
                yhigh_p = yhigh[order] if yhigh is not None else None
            else:
                xs_p, ys_p, yerr_p, ylow_p, yhigh_p = xs, ys, yerr, ylow, yhigh
            if yerr_p is not None or (ylow_p is not None and yhigh_p is not None):
                if not str(series.get("error_definition") or "").strip():
                    _append_warning(render_warnings, "curve_uncertainty_definition_missing")
                default_err_style = "band" if (ylow_p is not None or len(xs_p) > 20) else "errorbar"
                err_style = str(series.get("error_style", default_err_style))
                if err_style == "band" or ylow_p is not None:
                    lo_p = ylow_p if ylow_p is not None else (ys_p - yerr_p)
                    hi_p = yhigh_p if yhigh_p is not None else (ys_p + yerr_p)
                    ax.fill_between(
                        xs_p,
                        lo_p,
                        hi_p,
                        color=plot_kw["color"],
                        alpha=float(series.get("band_alpha", 0.20)),
                        edgecolor="none",
                        zorder=2,
                    )
                else:
                    ax.errorbar(
                        xs_p,
                        ys_p,
                        yerr=yerr_p,
                        fmt="none",
                        ecolor=plot_kw["color"],
                        elinewidth=0.9,
                        capsize=2.5,
                        alpha=0.85,
                        zorder=4,
                    )
            ax.plot(xs_p, ys_p, **plot_kw)

    first_s = panel["series"][0]
    default_x = "value" if first_s.get("type") == "histogram" else first_s.get("x_col", first_s.get("x", "x"))
    default_y = "count" if first_s.get("type") == "histogram" else first_s.get("y_col", first_s.get("y", "y"))
    ax.set(xlabel=panel.get("xlabel", default_x), ylabel=panel.get("ylabel", default_y))
    if bar_labels is not None and bar_xs is not None:
        ax.set_xticks(bar_xs)
        ax.set_xticklabels(
            bar_labels,
            rotation=float(panel.get("xtick_rotation", 18)),
            ha="right" if float(panel.get("xtick_rotation", 18)) else "center",
        )
    elif panel.get("xticks") is not None:
        ax.set_xticks(panel["xticks"])
        if panel.get("xticklabels") is not None:
            ax.set_xticklabels(
                panel["xticklabels"],
                rotation=float(panel.get("xtick_rotation", 0)),
                ha="right" if float(panel.get("xtick_rotation", 0)) else "center",
            )
    if panel.get("ylim"):
        ax.set_ylim(*panel["ylim"])
    if panel.get("xlim"):
        ax.set_xlim(*panel["xlim"])
    axis_mode = str(panel.get("axis_mode") or style.get("axis_mode") or "default").strip().lower()
    if axis_mode == "boxed":
        for sp in ax.spines.values():
            sp.set_visible(True)
        ax.tick_params(which="both", direction="in", top=True, right=True)
    elif panel.get("clean_spines", style.get("clean_spines", True)):
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
    if panel.get("minor_ticks", style.get("minor_ticks", False)):
        ax.minorticks_on()
        ax.tick_params(which="minor", length=2.2, width=0.55)
    for band in panel.get("reference_bands") or []:
        ax.axhspan(
            float(band["ymin"]),
            float(band["ymax"]),
            color=str(band.get("color", "#CBD5E1")),
            alpha=float(band.get("alpha", 0.32)),
            label=band.get("label"),
            zorder=1,
        )
    for rline in panel.get("reference_lines") or []:
        if "y" in rline:
            ax.axhline(
                float(rline["y"]),
                color=str(rline.get("color", "#374151")),
                linestyle=str(rline.get("ls", "--")),
                linewidth=float(rline.get("lw", 0.8)),
                label=rline.get("label"),
                zorder=2,
            )
        elif "x" in rline:
            ax.axvline(
                float(rline["x"]),
                color=str(rline.get("color", "#374151")),
                linestyle=str(rline.get("ls", "--")),
                linewidth=float(rline.get("lw", 0.8)),
                label=rline.get("label"),
                zorder=2,
            )
    curve_axis_mode = str(panel.get("axis_mode") or style.get("axis_mode") or "default").strip().lower()
    if curve_axis_mode == "boxed":
        for sp in ax.spines.values():
            sp.set_visible(True)
            sp.set_linewidth(0.8)
            sp.set_edgecolor("#1F2937")
        ax.tick_params(which="both", direction="in", top=True, right=True, length=3.2, width=0.65)
    ax.grid(alpha=0.22, linestyle="--", linewidth=0.55)
    if any(s.get("label") for s in panel["series"]) or any(b.get("label") for b in (panel.get("reference_bands") or [])):
        leg_kw: dict[str, Any] = {
            "loc": panel.get("legend_loc", "best"),
            "frameon": True,
            "framealpha": 0.90,
            "fontsize": float(panel.get("legend_fontsize", 6.8)),
            "ncol": int(panel.get("legend_ncol", 1)),
        }
        if panel.get("legend_bbox") is not None:
            leg_kw["bbox_to_anchor"] = tuple(panel["legend_bbox"])
        ax.legend(**leg_kw)


def render(recipe_path: str | Path, out_dir: str | Path | None = None) -> Path:
    """Validate recipe, compose figure, and emit manifest + render-receipt."""
    recipe_path = Path(recipe_path).resolve()
    recipe = apply_theme_to_recipe(json.loads(recipe_path.read_text(encoding="utf-8")))
    base = recipe_path.parent
    cache: dict[tuple[str, str], dict[str, Any]] = {}
    panels = validate_recipe(recipe, base, cache=cache)
    resolved_category = recipe.get("category") or infer_category_from_panels(panels)
    archetype = recipe.get("archetype")
    archetype_style = dict(ARCHETYPES[str(archetype)].get("default_style", {})) if archetype else {}
    style = {**archetype_style, **recipe.get("style", {})}
    rows, cols, ratios = infer_layout(len(panels), recipe.get("layout"))
    dims, dpi, formats = _resolve_output_spec(recipe)

    fields: dict[tuple[str, str, str], list[np.ndarray]] = {}
    explicit_ranges: dict[tuple[str, str, str], list[float]] = {}
    norm_opts: dict[tuple[str, str, str], dict[str, Any]] = {}
    contour_modes: set[str] = set()
    interpolations: set[str] = set()
    rasterized_any = False
    vector_mags: list[np.ndarray] = []
    vector_spans: list[float] = []
    explicit_vec_scales: list[float] = []
    last_vector_panel_index = -1
    for p_idx, p in enumerate(panels):
        if p["kind"] == "visual":
            for layer in p["layers"]:
                if layer["type"] == "contour":
                    plane = layer.get("plane", p.get("plane", "auto"))
                    d = load_surface((base / layer["data"]).resolve(), plane=plane, cache=cache)
                    key = _cbar_key(layer["field"], layer.get("unit"), layer, p)
                    fields.setdefault(key, []).append(_field(d, layer["field"]))
                    if key not in explicit_ranges and layer.get("range") is not None:
                        explicit_ranges[key] = [float(layer["range"][0]), float(layer["range"][1])]
                    norm_opts.setdefault(key, {
                        "scale_mode": str(layer.get("scale_mode", "linear")),
                        "linthresh": layer.get("linthresh"),
                        "linscale": float(layer.get("linscale", 1.0)),
                        "log_eps": float(layer.get("log_eps", 1e-12)),
                        "center_zero": bool(layer.get("center_zero", False)),
                        "vcenter": layer.get("vcenter"),
                        "symmetric_range": bool(layer.get("symmetric_range", True)),
                        "discrete_levels": layer.get("discrete_levels", style.get("discrete_levels")),
                        "boundaries": layer.get("boundaries", style.get("boundaries")),
                    })
                    if bool(layer.get("rasterize_contours", style.get("rasterize_contours", False))):
                        rasterized_any = True
                    contour_modes.add(str(layer.get("render_mode", "tricontourf")))
                    interpolations.add(str(d.get("interpolation", "nodal")))
                elif layer["type"] == "vector":
                    last_vector_panel_index = p_idx
                    plane = layer.get("plane", p.get("plane", "auto"))
                    d = load_surface((base / layer["data"]).resolve(), plane=plane, cache=cache)
                    u_v = _field(d, layer.get("u", "u"))
                    v_v = _field(d, layer.get("v", "v"))
                    xy_pts = _apply_coord_transform(
                        d["xy"],
                        layer.get("coord_scale", p.get("coord_scale")),
                        layer.get("coord_origin", p.get("coord_origin")),
                    )
                    mags_uv = np.hypot(u_v, v_v)
                    if p.get("xlim") is not None or p.get("ylim") is not None:
                        mask = np.ones(len(xy_pts), dtype=bool)
                        if p.get("xlim") is not None:
                            xlo, xhi = min(float(p["xlim"][0]), float(p["xlim"][1])), max(float(p["xlim"][0]), float(p["xlim"][1]))
                            mask &= (xy_pts[:, 0] >= xlo) & (xy_pts[:, 0] <= xhi)
                        if p.get("ylim") is not None:
                            ylo, yhi = min(float(p["ylim"][0]), float(p["ylim"][1])), max(float(p["ylim"][0]), float(p["ylim"][1]))
                            mask &= (xy_pts[:, 1] >= ylo) & (xy_pts[:, 1] <= yhi)
                        if np.any(mask):
                            mags_uv = mags_uv[mask]
                    vector_mags.append(mags_uv)
                    if p.get("xlim") is not None and p.get("ylim") is not None:
                        span = max(
                            abs(float(p["xlim"][1]) - float(p["xlim"][0])),
                            abs(float(p["ylim"][1]) - float(p["ylim"][0])),
                        )
                    else:
                        span = max(
                            float(xy_pts[:, 0].max() - xy_pts[:, 0].min()),
                            float(xy_pts[:, 1].max() - xy_pts[:, 1].min()),
                        )
                    vector_spans.append(span)
                    if layer.get("scale") is not None:
                        explicit_vec_scales.append(float(layer["scale"]))
                    if layer.get("color_by"):
                        c_field = layer["color_by"]
                        key = _cbar_key(c_field, layer.get("unit"), layer, p)
                        fields.setdefault(key, []).append(_field(d, c_field))
                        if key not in explicit_ranges and layer.get("range") is not None:
                            explicit_ranges[key] = [float(layer["range"][0]), float(layer["range"][1])]
                        norm_opts.setdefault(key, {
                            "scale_mode": str(layer.get("scale_mode", "linear")),
                            "linthresh": layer.get("linthresh"),
                            "linscale": float(layer.get("linscale", 1.0)),
                            "log_eps": float(layer.get("log_eps", 1e-12)),
                            "center_zero": bool(layer.get("center_zero", False)),
                            "vcenter": layer.get("vcenter"),
                            "symmetric_range": bool(layer.get("symmetric_range", True)),
                            "discrete_levels": layer.get("discrete_levels", style.get("discrete_levels")),
                            "boundaries": layer.get("boundaries", style.get("boundaries")),
                        })
        elif p["kind"] == "image" and p.get("colorbar") is not None:
            cb = p["colorbar"]
            key = _cbar_key(str(cb["field"]), cb.get("unit"), cb, p)
            rng = [float(cb["range"][0]), float(cb["range"][1])]
            fields.setdefault(key, []).append(np.asarray(rng, dtype=float))
            explicit_ranges.setdefault(key, rng)
            norm_opts.setdefault(key, {
                "scale_mode": str(cb.get("scale_mode", "linear")),
                "linthresh": cb.get("linthresh"),
                "linscale": float(cb.get("linscale", 1.0)),
                "log_eps": float(cb.get("log_eps", 1e-12)),
                "center_zero": bool(cb.get("center_zero", False)),
                "vcenter": cb.get("vcenter"),
                "symmetric_range": bool(cb.get("symmetric_range", True)),
                "discrete_levels": cb.get("discrete_levels", style.get("discrete_levels")),
                "boundaries": cb.get("boundaries", style.get("boundaries")),
            })
    shared_vec_scale: float | None = None
    if vector_mags and style.get("shared_vector_scale", True):
        if explicit_vec_scales:
            shared_vec_scale = explicit_vec_scales[0]
        else:
            joined_mag = np.concatenate(vector_mags)
            v_ref = float(np.percentile(joined_mag, 95)) if joined_mag.size else 1.0
            if v_ref <= 0.0:
                v_ref = 1.0
            span_ref = float(np.median(vector_spans)) if vector_spans else 1.0
            if span_ref <= 0.0:
                span_ref = 1.0
            target_len = float(style.get("vector_target_fraction", 0.065)) * span_ref
            shared_vec_scale = v_ref / max(target_len, 1e-12)
    render_warnings: list[str] = []
    norms: dict[tuple[str, str, str], Normalize] = {}
    if style.get("shared_colorbar", True):
        for key, values in fields.items():
            joined = np.concatenate(values)
            opts = norm_opts.get(key, {})
            norms[key] = _build_norm(
                float(joined.min()),
                float(joined.max()),
                scale_mode=str(opts.get("scale_mode", "linear")),
                linthresh=opts.get("linthresh"),
                linscale=float(opts.get("linscale", 1.0)),
                log_eps=float(opts.get("log_eps", 1e-12)),
                center_zero=bool(opts.get("center_zero", False)),
                vcenter=opts.get("vcenter"),
                symmetric_range=bool(opts.get("symmetric_range", True)),
                explicit_range=explicit_ranges.get(key),
                discrete_levels=opts.get("discrete_levels"),
                boundaries=opts.get("boundaries"),
                render_warnings=render_warnings,
            )

    preset_meta = JOURNAL_PRESETS.get(str(recipe.get("journal_preset") or ""), {})
    max_h_mm = preset_meta.get("max_height_mm")
    if max_h_mm is not None and (dims[1] * MM_PER_INCH) > float(max_h_mm) + 0.5:
        _append_warning(render_warnings, "figure_height_exceeds_journal_max")
    preset_fonts = list(preset_meta.get("font_sans") or ["DejaVu Sans", "Arial", "Helvetica"])
    panel_label_style = str(recipe.get("panel_label_style") or preset_meta.get("panel_label_style") or "paren_lower")
    rc_overrides: dict[str, Any] = {
        "pdf.fonttype": 42,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
        "font.family": "sans-serif",
        "font.sans-serif": preset_fonts,
        "mathtext.fontset": "dejavusans",
        "axes.unicode_minus": False,
        "axes.linewidth": 0.75,
        "xtick.major.width": 0.75,
        "ytick.major.width": 0.75,
        "xtick.direction": "out",
        "ytick.direction": "out",
    }
    if preset_meta.get("is_graphical_abstract"):
        rc_overrides.update({
            "font.size": 10.5,
            "axes.titlesize": 11.5,
            "axes.labelsize": 10.5,
            "xtick.labelsize": 9.5,
            "ytick.labelsize": 9.5,
            "legend.fontsize": 9.5,
            "figure.titlesize": 12.0,
        })
    elif dims[0] <= 8.5 or recipe.get("journal_preset"):
        rc_overrides.update({
            "font.size": 8.5,
            "axes.titlesize": 9.5,
            "axes.labelsize": 9.0,
            "xtick.labelsize": 8.0,
            "ytick.labelsize": 8.0,
            "legend.fontsize": 7.5,
            "figure.titlesize": 10.0,
        })
    layout_cfg = recipe.get("layout", {})
    h_ratios = layout_cfg.get("height_ratios")
    has_gridspec = any(isinstance(p.get("grid"), dict) for p in panels)
    with plt.rc_context(rc_overrides):
        if has_gridspec:
            fig = plt.figure(figsize=(dims[0], dims[1]), dpi=dpi, layout="constrained")
            gs_kw: dict[str, Any] = {}
            if ratios:
                gs_kw["width_ratios"] = ratios
            if h_ratios:
                gs_kw["height_ratios"] = h_ratios
            if layout_cfg.get("wspace") is not None:
                gs_kw["wspace"] = float(layout_cfg["wspace"])
            if layout_cfg.get("hspace") is not None:
                gs_kw["hspace"] = float(layout_cfg["hspace"])
            gs = fig.add_gridspec(rows, cols, **gs_kw)
            axes_list = []
            occupied: set[tuple[int, int]] = set()
            for index, panel in enumerate(panels):
                g = panel.get("grid")
                if not isinstance(g, dict):
                    raise ValueError(f"Panel {index} must define 'grid' when GridSpec spanning is enabled")
                r = int(g["row"])
                c = int(g["col"])
                rs = int(g.get("rowspan", 1))
                cs = int(g.get("colspan", 1))
                if r < 0 or c < 0 or rs < 1 or cs < 1 or r + rs > rows or c + cs > cols:
                    raise ValueError(f"Panel {index} grid {g!r} out of bounds for {rows}x{cols}")
                for rr in range(r, r + rs):
                    for cc in range(c, c + cs):
                        if (rr, cc) in occupied:
                            raise ValueError(f"Overlapping grid cell ({rr}, {cc}) at panel {index}")
                        occupied.add((rr, cc))
                axes_list.append(fig.add_subplot(gs[r : r + rs, c : c + cs]))
        else:
            gs_kw_sub: dict[str, Any] = {}
            if ratios:
                gs_kw_sub["width_ratios"] = ratios
            if h_ratios:
                gs_kw_sub["height_ratios"] = h_ratios
            if layout_cfg.get("wspace") is not None:
                gs_kw_sub["wspace"] = float(layout_cfg["wspace"])
            if layout_cfg.get("hspace") is not None:
                gs_kw_sub["hspace"] = float(layout_cfg["hspace"])
            fig, axes = plt.subplots(
                rows,
                cols,
                figsize=(dims[0], dims[1]),
                dpi=dpi,
                squeeze=False,
                layout="constrained",
                gridspec_kw=gs_kw_sub if gs_kw_sub else None,
            )
            axes_list = list(axes.flat)
        panel_bars = []
        vector_audits: list[dict[str, Any]] = []
        tracked_artists: list[tuple[str, Any]] = []
        panel_label_pos = str(recipe.get("panel_label_pos") or style.get("panel_label_pos") or "inside")
        for index, panel in enumerate(panels):
            ax = axes_list[index]
            if panel["kind"] == "visual":
                panel_bars.append((
                    ax,
                    _draw_visual(
                        ax,
                        panel,
                        base,
                        style,
                        norms,
                        cache,
                        shared_vector_scale=shared_vec_scale,
                        vector_audits=vector_audits,
                        render_warnings=render_warnings,
                        is_last_vector_panel=(index == last_vector_panel_index),
                        tracked_artists=tracked_artists,
                        panel_index=index,
                    ),
                ))
            elif panel["kind"] == "image":
                img_bars = _draw_image(
                    ax,
                    panel,
                    base,
                    style,
                    norms,
                    render_warnings,
                    tracked_artists=tracked_artists,
                    panel_index=index,
                )
                if img_bars:
                    panel_bars.append((ax, img_bars))
            else:
                _draw_curve(ax, panel, base, style, render_warnings)
            show_panel_label = panel.get("panel_label", recipe.get("panel_labels", True))
            inline_bottom_label = bool(show_panel_label and str(panel_label_pos).lower() == "bottom_inline")
            custom_lbl = panel.get("panel_label_text")
            lbl_text = str(custom_lbl) if custom_lbl else _format_panel_label(index, panel_label_style)
            if panel.get("title") or inline_bottom_label:
                t_pos = str(panel.get("title_pos") or style.get("title_pos") or ("bottom" if inline_bottom_label else "top")).lower()
                raw_title = str(panel.get("title") or "").strip()
                display_title = f"{lbl_text} {raw_title}".strip() if inline_bottom_label else raw_title
                if t_pos == "bottom":
                    t_art = ax.set_xlabel(
                        display_title,
                        labelpad=float(panel.get("title_pad", 3.5)),
                        fontsize=float(panel.get("title_fontsize", 8.5)),
                        fontweight=str(panel.get("title_weight", style.get("title_weight", "normal"))),
                    )
                elif t_pos in {"inside_top_left", "inside_top_right", "inside_top_center"}:
                    if t_pos == "inside_top_center":
                        tx_pos, ha_val = 0.50, "center"
                    elif t_pos == "inside_top_left":
                        tx_pos, ha_val = 0.03, "left"
                    else:
                        tx_pos, ha_val = 0.97, "right"
                    t_bbox = (
                        dict(boxstyle="round,pad=0.10", facecolor="white", edgecolor="none", alpha=0.86)
                        if panel.get("title_bbox", style.get("title_bbox", True))
                        else None
                    )
                    t_art = ax.text(
                        tx_pos,
                        float(panel.get("title_y", 0.97)),
                        display_title,
                        transform=ax.transAxes,
                        ha=ha_val,
                        va="top",
                        fontsize=float(panel.get("title_fontsize", 7.8)),
                        fontweight=str(panel.get("title_weight", "bold")),
                        color="#111111",
                        bbox=t_bbox,
                        zorder=8,
                    )
                else:
                    t_loc = str(panel.get("title_loc") or style.get("title_loc") or "center")
                    t_art = ax.set_title(
                        display_title,
                        loc=t_loc,
                        pad=float(panel.get("title_pad", 4.0)),
                        fontsize=float(panel.get("title_fontsize", 8.5)),
                        fontweight=str(panel.get("title_weight", style.get("title_weight", "normal"))),
                    )
                tracked_artists.append((f"panel_{index}_title", t_art))
            leg = ax.get_legend()
            if leg is not None:
                tracked_artists.append((f"panel_{index}_legend", leg))
            if show_panel_label and not inline_bottom_label:
                if panel_label_pos == "outside":
                    lx, ly = tuple(recipe.get("panel_label_xy") or (-0.06, 1.04))
                    label_kw: dict[str, Any] = {
                        "transform": ax.transAxes,
                        "va": "bottom",
                        "ha": "left",
                        "weight": "bold",
                        "fontsize": float(recipe.get("panel_label_fontsize", 9.5)),
                    }
                else:
                    lx, ly = 0.02, 0.97
                    label_kw = {
                        "transform": ax.transAxes,
                        "va": "top",
                        "ha": "left",
                        "weight": "bold",
                        "fontsize": float(recipe.get("panel_label_fontsize", 9.5)),
                    }
                    if panel["kind"] == "visual":
                        label_kw["bbox"] = dict(boxstyle="round,pad=0.14", facecolor="white", edgecolor="none", alpha=0.78)
                lbl_art = ax.text(lx, ly, lbl_text, **label_kw)
                tracked_artists.append((f"panel_{index}_label", lbl_art))
        if not has_gridspec:
            for ax in axes_list[len(panels):]:
                ax.axis("off")

        def _cbar_label(key: tuple[str, str, str], bar_layer: dict[str, Any]) -> str:
            custom = bar_layer.get("bar_label") or style.get("bar_label")
            if custom:
                return str(custom)
            name, unit, _ = key
            return f"{name} ({unit})" if unit else name

        def _cbar_kwargs(bar_layer: dict[str, Any]) -> dict[str, Any]:
            loc = str(bar_layer.get("colorbar_location") or style.get("colorbar_location") or "right").lower()
            ext = str(bar_layer.get("colorbar_extend") or style.get("colorbar_extend") or "neither")
            kw: dict[str, Any] = {"extend": ext}
            if loc in {"bottom", "top"}:
                kw["location"] = loc
                kw["orientation"] = "horizontal"
                kw["shrink"] = float(bar_layer.get("colorbar_shrink", style.get("colorbar_shrink", 0.72)))
                kw["aspect"] = float(bar_layer.get("colorbar_aspect", style.get("colorbar_aspect", 38.0)))
                kw["pad"] = float(bar_layer.get("colorbar_pad", style.get("colorbar_pad", 0.03)))
            else:
                kw["shrink"] = float(bar_layer.get("colorbar_shrink", style.get("colorbar_shrink", 0.84)))
                if bar_layer.get("colorbar_aspect") or style.get("colorbar_aspect"):
                    kw["aspect"] = float(bar_layer.get("colorbar_aspect", style.get("colorbar_aspect")))
                if bar_layer.get("colorbar_pad") or style.get("colorbar_pad"):
                    kw["pad"] = float(bar_layer.get("colorbar_pad", style.get("colorbar_pad")))
            return kw

        def _apply_cbar_ticks(cbar_obj, norm_obj: Normalize | None, bar_layer: dict[str, Any]) -> None:
            cbar_obj.outline.set_linewidth(0.6)
            cbar_obj.outline.set_edgecolor("#333333")
            cbar_obj.ax.tick_params(length=2.8, width=0.6, labelsize=7.8)
            custom_ticks = bar_layer.get("cbar_ticks") or style.get("cbar_ticks")
            if custom_ticks:
                cbar_obj.set_ticks([float(v) for v in custom_ticks])
            elif isinstance(norm_obj, BoundaryNorm):
                bounds = list(norm_obj.boundaries)
                if len(bounds) <= 9:
                    cbar_obj.set_ticks(bounds)
                else:
                    step = max(1, len(bounds) // 6)
                    ticks = bounds[::step]
                    if abs(ticks[-1] - bounds[-1]) > 1e-9:
                        ticks.append(bounds[-1])
                    cbar_obj.set_ticks(ticks)
            elif norm_obj is not None and not isinstance(norm_obj, (LogNorm, SymLogNorm)):
                n_lo, n_hi, nice_ticks = _nice_bounds(float(norm_obj.vmin), float(norm_obj.vmax))
                span = max(abs(float(norm_obj.vmax) - float(norm_obj.vmin)), 1e-12)
                if nice_ticks and abs(n_lo - float(norm_obj.vmin)) <= 1e-6 * span and abs(n_hi - float(norm_obj.vmax)) <= 1e-6 * span:
                    cbar_obj.set_ticks(nice_ticks)
                else:
                    cbar_obj.locator = MaxNLocator(nbins=6, symmetric=isinstance(norm_obj, TwoSlopeNorm) and abs(norm_obj.vcenter) < 1e-12)
                    cbar_obj.update_ticks()
            cbar_fmt = bar_layer.get("cbar_format") or style.get("cbar_format")
            if cbar_fmt:
                cbar_obj.formatter = FormatStrFormatter(str(cbar_fmt))
                cbar_obj.update_ticks()
            lbl_pos = str(bar_layer.get("colorbar_label_pos") or style.get("colorbar_label_pos") or "").lower()
            loc = str(bar_layer.get("colorbar_location") or style.get("colorbar_location") or "right").lower()
            if loc in {"bottom", "top"} and lbl_pos in {"top", "bottom"}:
                cbar_obj.ax.xaxis.set_label_position(lbl_pos)
                cbar_obj.set_label(
                    cbar_obj.ax.get_xlabel(),
                    labelpad=float(bar_layer.get("colorbar_label_pad", style.get("colorbar_label_pad", 4.0))),
                    fontsize=float(bar_layer.get("colorbar_label_fontsize", style.get("colorbar_label_fontsize", 8.5))),
                    fontweight=str(bar_layer.get("colorbar_label_weight", style.get("colorbar_label_weight", "bold"))),
                )

        cbar_axes_list: list[Any] = []
        if style.get("shared_colorbar", True):
            for key, norm in norms.items():
                relevant = [ax for ax, bars in panel_bars if any(bar_key == key for bar_key, _, _ in bars)]
                artist, bar_layer = next((artist, lyr) for _, bars in panel_bars for bar_key, artist, lyr in bars if bar_key == key)
                cbar = fig.colorbar(
                    ScalarMappable(norm=norm, cmap=artist.cmap),
                    ax=relevant,
                    label=_cbar_label(key, bar_layer),
                    **_cbar_kwargs(bar_layer),
                )
                _apply_cbar_ticks(cbar, norm, bar_layer)
                cbar_axes_list.append(cbar.ax)
        else:
            for ax, bars in panel_bars:
                for key, artist, bar_layer in bars:
                    cbar = fig.colorbar(
                        artist,
                        ax=ax,
                        label=_cbar_label(key, bar_layer),
                        **_cbar_kwargs(bar_layer),
                    )
                    _apply_cbar_ticks(cbar, getattr(artist, "norm", None), bar_layer)
                    cbar_axes_list.append(cbar.ax)

        if recipe.get("callout_connectors"):
            draw_callout_connectors(
                fig,
                axes_list,
                recipe["callout_connectors"],
                check_linewidth=lambda raw, default: _check_linewidth(raw, default, render_warnings),
            )
        if recipe.get("highlight_boxes"):
            draw_highlight_boxes(
                fig,
                axes_list,
                recipe["highlight_boxes"],
                check_linewidth=lambda raw, default: _check_linewidth(raw, default, render_warnings),
            )
        if recipe.get("table_grid"):
            draw_table_grid(
                fig,
                axes_list,
                cbar_axes_list,
                recipe["table_grid"],
                check_linewidth=lambda raw, default: _check_linewidth(raw, default, render_warnings),
            )
        suptitle_drawn = False
        deferred_caption: str | None = None
        if recipe.get("caption"):
            if recipe.get("journal_preset") and not (recipe.get("show_suptitle", False) or recipe.get("allow_internal_suptitle", False)):
                deferred_caption = str(recipe["caption"])
                _append_warning(render_warnings, "journal_figure_avoid_internal_suptitle")
            else:
                st_art = fig.suptitle(recipe["caption"])
                tracked_artists.append(("suptitle", st_art))
                suptitle_drawn = True
                if recipe.get("journal_preset") and not recipe.get("allow_internal_suptitle", False):
                    _append_warning(render_warnings, "journal_figure_avoid_internal_suptitle")

        layout_overlaps = _detect_layout_overlaps(fig, tracked_artists)
        if layout_overlaps:
            pairs = ", ".join(f"{item['a']} overlaps {item['b']}" for item in layout_overlaps[:8])
            plt.close(fig)
            raise ValueError(f"layout overlap detected; figure was not written: {pairs}")
        blocked = [
            code
            for code in (
                "thin_linewidth_below_0_5pt",
                "inset_overlaps_visual_domain",
                "curve_uncertainty_definition_missing",
                "center_zero_outside_data_range",
                "log_norm_clamped_nonpositive",
                "bright_cmap_endpoint_on_white_vector_background",
                "vector_color_by_exceeds_in_plane_speed_verify_label",
            )
            if code in render_warnings
        ]
        if blocked:
            plt.close(fig)
            raise ValueError("figure was not written: " + ", ".join(blocked))
        raw_output = Path(_required(recipe, "output"))
        target_dir = Path(out_dir).resolve() if out_dir else (base / raw_output).resolve().parent
        target_dir.mkdir(parents=True, exist_ok=True)
        stem = raw_output.stem
        written: list[Path] = []
        exported_tiff = False
        for fmt in formats:
            out_file = (base / raw_output).resolve() if (not out_dir and fmt == raw_output.suffix.lstrip(".").lower()) else (target_dir / f"{stem}.{fmt}")
            out_file.parent.mkdir(parents=True, exist_ok=True)
            if fmt in {"tiff", "tif"}:
                from PIL import Image

                buf = io.BytesIO()
                fig.savefig(buf, format="png", dpi=dpi)
                buf.seek(0)
                with Image.open(buf) as im:
                    im.convert("RGB").save(out_file, format="TIFF", compression="tiff_lzw", dpi=(dpi, dpi))
                exported_tiff = True
            else:
                fig.savefig(out_file, format=fmt, dpi=dpi)
            written.append(out_file)
        plt.close(fig)

    scene_entry = {
        "name": stem,
        "kind": "composite",
        "category": resolved_category,
        "archetype": archetype,
        "print_inches": dims[0],
        "print_height_inches": dims[1],
        "dpi_floor": dpi,
        "surfaces": sorted({str(p.get("region")) for p in panels if p.get("region")}),
    }
    manifest = {
        "schema_version": 1,
        "tool": "scripts/figure_composer.py",
        "scenes": [{"scene": scene_entry, "surfaces": []}],
    }
    captions_file: str | None = None
    if recipe.get("captions_out") or style.get("export_captions"):
        cap_target = (
            (base / str(recipe["captions_out"])).resolve()
            if recipe.get("captions_out")
            else (target_dir / "captions.md")
        )
        captions_file = str(
            export_captions_md(
                cap_target,
                stem=stem,
                caption=deferred_caption or recipe.get("caption"),
                panels=panels,
                journal_preset=recipe.get("journal_preset"),
            )
        )
    receipt_item: dict[str, Any] = {
        "scene": stem,
        "kind": "composite",
        "category": resolved_category,
        "archetype": archetype,
        "journal_preset": recipe.get("journal_preset"),
        "pdf_fonttype": 42,
        "formats": formats,
        "contour_render_mode": sorted(contour_modes) if contour_modes else None,
        "interpolation": sorted(interpolations) if interpolations else None,
        "rasterized_contours": rasterized_any,
        "shared_vector_scale": round(float(shared_vec_scale), 6) if shared_vec_scale is not None else None,
        "vectors": vector_audits if vector_audits else None,
        "layout_overlaps": layout_overlaps,
        "suptitle_drawn": suptitle_drawn,
        "deferred_caption": deferred_caption,
        "captions_file": captions_file,
        "warnings": render_warnings,
        "files": [str(p) for p in written],
        "surfaces": scene_entry["surfaces"],
    }
    if exported_tiff:
        receipt_item["tiff_spec"] = {"mode": "RGB", "compression": "tiff_lzw"}
    receipt = {
        "schema_version": 1,
        "tool": "scripts/figure_composer.py",
        "renderer": f"Matplotlib {matplotlib.__version__} (Agg)",
        "receipts": [receipt_item],
    }
    # omp-portable-adapter: composer output manifests are portable figure inputs.
    (target_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    (target_dir / "render-receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    return written[0]


def _outline_loop_count_2d(b_edges: np.ndarray) -> int:
    """Count closed connected components in undirected 2D boundary edges."""
    if b_edges.size == 0:
        return 0
    parent: dict[int, int] = {}

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a_raw, b_raw in b_edges:
        a, b = int(a_raw), int(b_raw)
        parent.setdefault(a, a)
        parent.setdefault(b, b)
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra
    return len({_find(k) for k in parent})


def render_animation(spec_path: str | Path, out_dir: str | Path | None = None) -> Path:
    """Render 2D planar slice frames with Matplotlib and package a fixed-palette GIF."""
    from PIL import Image

    spec_file = Path(spec_path).resolve()
    spec = json.loads(spec_file.read_text(encoding="utf-8"))
    base = spec_file.parent
    anim_kind = spec.get("animation_kind")
    if anim_kind not in {"transient", "parameter-sweep"}:
        raise ValueError(f"2D composer animation supports transient or parameter-sweep, got {anim_kind!r}")
    name = str(_required(spec, "name")).strip()
    scene = _required(spec, "scene")
    field_name = str(scene.get("field") or scene.get("array") or "").strip()
    if not field_name:
        raise ValueError("Animation scene requires 'field' or 'array'")
    frames_in = spec.get("frames") or []
    if len(frames_in) < 2:
        raise ValueError("Animation requires at least 2 frames")
    duration_ms = int(spec.get("duration_ms", 250))
    loop = int(spec.get("loop", 0))
    plane = str(scene.get("plane", "auto"))
    target_dir = Path(out_dir).resolve() if out_dir else (spec_file.parent / name).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)

    loaded_frames: list[dict[str, Any]] = []
    cache: dict[tuple[str, str], dict[str, Any]] = {}
    prev_t: float | None = None
    for idx, frame in enumerate(frames_in):
        time_s = frame.get("time_s")
        if anim_kind == "transient":
            if isinstance(time_s, bool) or not isinstance(time_s, (int, float)) or not math.isfinite(float(time_s)):
                raise ValueError(f"transient frame {idx}: finite time_s is required")
            t_val = float(time_s)
            if prev_t is not None and t_val <= prev_t:
                raise ValueError(f"transient frame {idx}: time_s must strictly increase")
            prev_t = t_val
        raw_npz = _required(frame, "npz")
        surf_path = (base / str(raw_npz)).resolve()
        surf = load_surface(surf_path, plane=plane, cache=cache)
        vals = _field(surf, field_name)
        label = str(frame.get("label") or (f"t = {float(time_s):g} s" if time_s is not None else f"frame {idx}"))
        loaded_frames.append({
            "index": idx,
            "source": str(surf_path),
            "label": label,
            "time_s": float(time_s) if time_s is not None else None,
            "surface": surf,
            "values": vals,
        })

    explicit_range = scene.get("range")
    if isinstance(explicit_range, (list, tuple)) and len(explicit_range) == 2:
        vmin, vmax = float(explicit_range[0]), float(explicit_range[1])
        range_source = "explicit"
    else:
        all_vals = np.concatenate([item["values"] for item in loaded_frames])
        vmin, vmax = float(all_vals.min()), float(all_vals.max())
        range_source = "frozen-global"
    norm = Normalize(vmin, vmax)
    cmap_name = str(scene.get("cmap", "viridis"))
    cmap_obj = _resolve_cmap(cmap_name)
    dims = [float(v) for v in (scene.get("print_inches") or [5.4, 4.4])]
    dpi = int(scene.get("dpi", 200))
    bar_label = str(scene.get("bar_title") or (f"{field_name} [{_canonical_unit(scene.get('units'))}]" if scene.get("units") else field_name))
    bar_fmt = scene.get("bar_format")
    levels = np.linspace(vmin, vmax, max(2, int(scene.get("n_levels", 161))))

    rc_overrides = {
        "font.size": 8.5,
        "axes.titlesize": 9.5,
        "axes.labelsize": 8.5,
        "xtick.labelsize": 7.5,
        "ytick.labelsize": 7.5,
    }
    pil_images = []
    frame_receipts: list[dict[str, Any]] = []
    with plt.rc_context(rc_overrides):
        for item in loaded_frames:
            surf = item["surface"]
            x, y = surf["xy"].T
            mesh = tri.Triangulation(x, y, surf["triangles"])
            fig, ax = plt.subplots(figsize=(dims[0], dims[1]), dpi=dpi, layout="constrained")
            if vmax <= vmin:
                artist = ax.tripcolor(mesh, item["values"], shading="gouraud", cmap=cmap_obj, norm=norm)
            else:
                artist = ax.tricontourf(
                    mesh,
                    np.clip(item["values"], vmin, vmax),
                    levels=levels,
                    cmap=cmap_obj,
                    norm=norm,
                    extend="neither",
                )
            b_edges = _boundary_edges(surf["triangles"], surf["xy"])
            outline_loops = None
            if scene.get("show_outline", True) and b_edges.size:
                outline_loops = _outline_loop_count_2d(b_edges)
                ax.add_collection(LineCollection(surf["xy"][b_edges], colors="#222222", linewidths=1.0, zorder=4))
            ax.set_aspect("equal", adjustable="box")
            ax.set(xlabel=scene.get("xlabel", "x [m]"), ylabel=scene.get("ylabel", "y [m]"))
            ax.set_title(item["label"])
            px = (float(x.max()) - float(x.min())) * 0.03
            py = (float(y.max()) - float(y.min())) * 0.03
            ax.set_xlim(float(x.min()) - px, float(x.max()) + px)
            ax.set_ylim(float(y.min()) - py, float(y.max()) + py)
            if scene.get("invert_x"):
                ax.invert_xaxis()
            if scene.get("invert_y"):
                ax.invert_yaxis()
            cbar = fig.colorbar(
                ScalarMappable(norm=norm, cmap=cmap_obj),
                ax=ax,
                label=bar_label,
                shrink=0.86,
            )
            cbar.locator = MaxNLocator(nbins=6)
            if bar_fmt:
                cbar.formatter = FormatStrFormatter(str(bar_fmt))
            cbar.update_ticks()
            png_path = target_dir / f"{name}_frame_{item['index']:04d}.png"
            fig.savefig(png_path, format="png", dpi=dpi)
            plt.close(fig)
            img = Image.open(png_path).convert("RGB")
            pil_images.append(img)
            frame_receipts.append({
                "index": item["index"],
                "png": str(png_path),
                "label": item["label"],
                "time_s": item["time_s"],
                "source": item["source"],
                "range": [vmin, vmax],
                "width": img.width,
                "height": img.height,
                "bytes": png_path.stat().st_size,
                "welded_duplicate_vertices": int(surf.get("duplicate_vertices", _count_duplicate_vertices(surf["xy"]))),
                "outline_loops": outline_loops,
            })

    gif_path = target_dir / f"{name}.gif"
    pal_img = _build_gif_palette_image(cmap_name)
    gif_frames = [img.quantize(palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG) for img in pil_images]
    gif_frames[0].save(
        gif_path,
        save_all=True,
        append_images=gif_frames[1:],
        duration=duration_ms,
        loop=loop,
        disposal=2,
    )
    receipt = {
        "schema_version": 1,
        "tool": "scripts/figure_composer.py",
        "stage": "animate",
        "renderer": f"Matplotlib {matplotlib.__version__} (Agg)",
        "animation_kind": anim_kind,
        "name": name,
        "gif": str(gif_path),
        "gif_bytes": gif_path.stat().st_size,
        "frame_count": len(frame_receipts),
        "duration_ms": duration_ms,
        "loop": loop,
        "color_range": [vmin, vmax],
        "range_source": range_source,
        "frames": frame_receipts,
    }
    # omp-portable-adapter: animation receipts are portable composer outputs.
    (target_dir / "animation-receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    return gif_path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render an A-F composite publication figure or 2D animation from JSON.")
    parser.add_argument("recipe")
    parser.add_argument("--out-dir", default=None)
    parser.add_argument("--animate", action="store_true", help="Treat input path as a 2D slice animation spec")
    args = parser.parse_args(argv)
    out = render_animation(args.recipe, out_dir=args.out_dir) if args.animate else render(args.recipe, out_dir=args.out_dir)
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

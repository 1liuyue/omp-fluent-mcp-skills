"""Project worker behind the fluent-sim-flow visualization CLI.

The skill package stays standard-library-only so it can be copied between
projects; this worker holds the two project-dependent halves: reading fields
through ``ansys-fluent-core`` and rendering through PyVista.

Called by ``omp_platform.checks.viz``; not meant as a stable
end-user interface. Run it directly only to debug a figure.

    python -m omp_platform.render.fluent_viz_worker probe   --case c.cas.h5 --data c.dat.h5
    python -m omp_platform.render.fluent_viz_worker extract --case c.cas.h5 --data c.dat.h5 \
                                                --scene scene.json --out dir
    python -m omp_platform.render.fluent_viz_worker render  --manifest dir/manifest.json

The worker binds to core's public field-data facade and proves these names exist
before reading: ScalarFieldDataRequest, SurfaceFieldDataRequest,
VectorFieldDataRequest, SurfaceDataType. Version ranges cannot express that
contract - visualization 0.27/0.28 declare core 0.43 usable yet import private
modules 0.43 removed, while 0.29 matches the source and refuses 0.43 - so the
probe, not a version check, decides whether this environment can read fields.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import numpy as np

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from _viz_common import (  # noqa: E402
    area_weighted_cell_to_point as _common_cell_to_point,
    build_gif_palette_image as _build_gif_palette_image,
    count_duplicate_vertices as _count_duplicate_vertices,
    reject_banned_cmap as _reject_banned_cmap,
    spatial_poisson_subsample as _spatial_poisson_subsample,
    weld_vertex_indices as _weld_vertex_indices,
)

CONTRACT = (
    "ScalarFieldDataRequest",
    "SurfaceFieldDataRequest",
    "VectorFieldDataRequest",
    "SurfaceDataType",
)
SCHEMA_VERSION = 1
DEFAULT_SIZE = [1400, 900]

# Declared before any field value is read. scene.distribution may narrow them;
# the effective policy is echoed into the render receipt so QC knows the
# threshold was frozen before results existed.
DISTRIBUTION_DEFAULTS = {
    "endpoint_fraction": 0.02,
    "quantile_probabilities": [0.0, 0.01, 0.05, 0.25, 0.5, 0.75, 0.95, 0.99, 1.0],
    "near_endpoint_warn_fraction": 0.15,
}


def distribution_policy(scene: dict) -> dict:
    """Freeze endpoint band, quantiles and warning threshold for one scene."""
    declared = scene.get("distribution")
    if declared is None:
        declared = {}
    if not isinstance(declared, dict):
        die(f"scene {scene['name']!r}: distribution must be an object")
    policy = dict(DISTRIBUTION_DEFAULTS)
    for key in ("endpoint_fraction", "near_endpoint_warn_fraction"):
        if key in declared:
            value = float(declared[key])
            if not 0.0 < value <= 1.0:
                die(f"scene {scene['name']!r}: distribution.{key} must be in (0, 1]")
            policy[key] = value
    if "quantile_probabilities" in declared:
        probs = [float(value) for value in declared["quantile_probabilities"]]
        if not probs or any(not 0.0 <= value <= 1.0 for value in probs) or sorted(probs) != probs:
            die(f"scene {scene['name']!r}: distribution.quantile_probabilities must be sorted in [0, 1]")
        policy["quantile_probabilities"] = probs
    policy["declared_in"] = "scene.distribution" if declared else "worker.default"
    return policy


def _display_bounds(display_range) -> tuple[float, float] | None:
    if (
        isinstance(display_range, (list, tuple))
        and len(display_range) == 2
        and all(isinstance(value, (int, float)) and math.isfinite(float(value)) for value in display_range)
        and float(display_range[0]) <= float(display_range[1])
    ):
        return float(display_range[0]), float(display_range[1])
    return None


def _sample_coords(mesh, association: str, n_values: int) -> np.ndarray | None:
    """Return 3D sample coordinates aligned with values (cell centers or point coords)."""
    if n_values <= 0:
        return None
    if association in ("node", "point") and n_values == mesh.n_points:
        return np.asarray(mesh.points, dtype=float)
    if association == "cell" and n_values == mesh.n_cells:
        return np.asarray(mesh.cell_centers().points, dtype=float)
    if n_values == mesh.n_cells:
        return np.asarray(mesh.cell_centers().points, dtype=float)
    if n_values == mesh.n_points:
        return np.asarray(mesh.points, dtype=float)
    return None


def _surface_mesh_geometry(vertices, connectivity) -> dict:
    """Compute surface-only edge lengths, element types, and worst sliver-face location."""
    pts = np.asarray(vertices, dtype=float).reshape(-1, 3)
    conn = np.asarray(connectivity, dtype=int).ravel()
    elem_types = {"line": 0, "triangle": 0, "quad": 0, "polygon": 0}
    edge_lengths: list[float] = []
    worst_ar: float | None = None
    worst_loc: list[float] | None = None
    pos = 0
    face_count = 0
    n_conn = len(conn)
    while pos < n_conn:
        k = int(conn[pos])
        ids = conn[pos + 1 : pos + 1 + k]
        pos += 1 + k
        face_count += 1
        if k == 2:
            elem_types["line"] += 1
        elif k == 3:
            elem_types["triangle"] += 1
        elif k == 4:
            elem_types["quad"] += 1
        else:
            elem_types["polygon"] += 1
        if k < 2:
            continue
        face_pts = pts[ids]
        segs = (
            [float(np.linalg.norm(face_pts[1] - face_pts[0]))]
            if k == 2
            else [float(np.linalg.norm(face_pts[(i + 1) % k] - face_pts[i])) for i in range(k)]
        )
        edge_lengths.extend(segs)
        if k >= 3:
            min_e = min(segs)
            max_e = max(segs)
            ar = (max_e / min_e) if min_e > 0.0 else float("inf")
            if math.isfinite(ar) and (worst_ar is None or ar > worst_ar):
                worst_ar = ar
                worst_loc = [round(float(v), 6) for v in face_pts.mean(axis=0)]
    return {
        "vertex_count": int(len(pts)),
        "face_count": int(face_count),
        "element_types": {key: val for key, val in elem_types.items() if val},
        "edge_length_range": (
            [round(float(min(edge_lengths)), 6), round(float(max(edge_lengths)), 6)] if edge_lengths else None
        ),
        "edge_length_p95": round(float(np.quantile(edge_lengths, 0.95)), 6) if edge_lengths else None,
        "face_aspect_ratio_max": round(float(worst_ar), 4) if worst_ar is not None else None,
        "worst_aspect_location": worst_loc,
        "source": "surface-geometry-check",
        "note": "Geometric edge/aspect check only; not Fluent Orthogonal Quality or Skewness",
    }


def distribution_metrics(
    values,
    association: str,
    policy: dict,
    display_range=None,
    range_source: str = "data",
    surface: str | None = None,
    coords=None,
) -> tuple[dict, np.ndarray]:
    """Finite count, quantiles and endpoint/clipping fractions for one drawn field.

    Near-endpoint bands live inside the effective range (display range when
    frozen, otherwise the finite data range). Samples outside a display range
    are counted only as clipped, so the two numbers never blend together. A
    constant/degenerate field leaves the band fractions null, never zero.
    """
    arr = np.asarray(values, dtype=float).ravel()
    total = int(arr.size)
    finite_mask = np.isfinite(arr)
    finite = arr[finite_mask]
    count = int(finite.size)
    record: dict = {
        "finite_count": count,
        "total_count": total,
        "non_finite_count": total - count,
        "association": association,
        "sampling_weight": "equal-per-sample",
        "endpoint_definition": None,
        "data_range": None,
        "min_location": None,
        "max_location": None,
        "quantiles": None,
        "near_low_fraction": None,
        "near_high_fraction": None,
        "clipped_below_fraction": None,
        "clipped_above_fraction": None,
        "constant_field": None,
    }
    if surface is not None:
        record["surface"] = surface
    if count == 0:
        record["untested_reason"] = "no_finite_samples"
        return record, finite
    low, high = float(finite.min()), float(finite.max())
    record["data_range"] = [low, high]
    if coords is not None:
        pts = np.asarray(coords, dtype=float).reshape(-1, 3)
        if len(pts) == total:
            finite_pts = pts[finite_mask]
            record["min_location"] = [round(float(v), 6) for v in finite_pts[int(np.argmin(finite))]]
            record["max_location"] = [round(float(v), 6) for v in finite_pts[int(np.argmax(finite))]]
    probs = list(policy["quantile_probabilities"])
    record["quantiles"] = {
        "probabilities": probs,
        "values": [float(value) for value in np.quantile(finite, probs)],
    }
    bounds = _display_bounds(display_range) or (low, high)
    lo, hi = bounds
    span = hi - lo
    constant = high <= low
    record["constant_field"] = bool(constant)
    if span > 0 and not constant:
        eps = float(policy["endpoint_fraction"]) * span
        record["near_low_fraction"] = round(float(((finite >= lo) & (finite <= lo + eps)).mean()), 6)
        record["near_high_fraction"] = round(float(((finite <= hi) & (finite >= hi - eps)).mean()), 6)
        record["endpoint_definition"] = (
            f"within {float(policy['endpoint_fraction']):.6g} of {range_source} span "
            f"[{lo:.6g}, {hi:.6g}] from each end, inclusive; "
            "outside-display-range samples count only as clipped"
        )
    else:
        record["untested_reason"] = "constant_field" if constant else "degenerate_range"
        record["endpoint_definition"] = "endpoint bands undefined for a constant/degenerate range"
    display = _display_bounds(display_range)
    if display is not None:
        record["clipped_below_fraction"] = round(float((finite < display[0]).mean()), 6)
        record["clipped_above_fraction"] = round(float((finite > display[1]).mean()), 6)
    return record, finite


def die(message: str) -> "NoReturn":
    print(f"worker: {message}", file=sys.stderr)
    raise SystemExit(2)


def core_version() -> str:
    try:
        import importlib.metadata as metadata

        return metadata.version("ansys-fluent-core")
    except Exception:
        return "unknown"


def contract():
    try:
        from ansys.fluent.core.fields import field_data as module
    except ModuleNotFoundError as exc:
        die(f"ansys-fluent-core has no fields.field_data ({exc})")
    missing = [name for name in CONTRACT if not hasattr(module, name)]
    if missing:
        die(
            f"ansys-fluent-core {core_version()} exposes a different field-data "
            f"contract; missing {missing}"
        )
    return module


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inputs(case: str, data: str) -> tuple[Path, Path]:
    case_path = Path(case).expanduser().resolve()
    data_path = Path(data).expanduser().resolve()
    for path in (case_path, data_path):
        if not path.is_file():
            die(f"input does not exist: {path}")
    return case_path, data_path


def open_session(case: Path, data: Path):
    from ansys.fluent.core.execution.session.file import FileSession

    return FileSession(str(case), str(data))


def known(field_data, scene: dict) -> None:
    surfaces = set(field_data.surfaces().keys())
    unknown = [name for name in scene["surfaces"] if name not in surfaces]
    if unknown:
        die(
            f"scene {scene['name']!r}: unknown surfaces {unknown}; "
            f"this case exposes {sorted(surfaces)}"
        )
    if scene["kind"] == "contour":
        allowed = set(field_data.scalar_fields().keys())
        if scene["field"] not in allowed:
            die(f"scene {scene['name']!r}: {scene['field']!r} is not a scalar field")
    elif scene["kind"] == "vector":
        allowed = set(field_data.vector_fields().keys())
        if scene["field"] not in allowed:
            die(
                f"scene {scene['name']!r}: {scene['field']!r} is not a vector field; "
                f"this case exposes {sorted(allowed)}"
            )


def safe(text: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in text)


def fetch(field_data, scene: dict, module) -> list[dict]:
    surfaces = list(scene["surfaces"])
    geometry = module.SurfaceFieldDataRequest(
        surfaces=surfaces,
        data_types=[module.SurfaceDataType.Vertices, module.SurfaceDataType.FacesConnectivity],
        flatten_connectivity=True,
    )
    requests = [geometry]
    scalar_request = None
    vector_request = None
    if scene["kind"] == "contour":
        scalar_request = module.ScalarFieldDataRequest(
            field_name=scene["field"],
            surfaces=surfaces,
            node_value=bool(scene.get("node_values", False)),
            boundary_value=bool(scene.get("boundary_value", False)),
        )
        requests.append(scalar_request)
    elif scene["kind"] == "vector":
        vector_request = module.VectorFieldDataRequest(
            field_name=scene["field"], surfaces=surfaces
        )
        requests.append(vector_request)

    batch = field_data.new_batch()
    batch.add_requests(*requests)
    response = batch.get_response()

    payloads = []
    for name in surfaces:
        geometry_data = response.get_field_data(geometry)[name]
        arrays = {
            "vertices": np.asarray(geometry_data.vertices),
            "connectivity": np.asarray(geometry_data.connectivity),
        }
        record = {
            "surface": name,
            "vertex_count": int(arrays["vertices"].size),
            "connectivity_count": int(arrays["connectivity"].size),
        }
        if scalar_request is not None:
            values = np.asarray(response.get_field_data(scalar_request)[name])
            arrays["values"] = values
            record.update(
                {
                    "field": scene["field"],
                    "association": "node" if scene.get("node_values") else "cell",
                    "value_count": int(values.size),
                    "finite": int(np.isfinite(values).sum()),
                    "min": float(np.nanmin(values)),
                    "max": float(np.nanmax(values)),
                }
            )
        if vector_request is not None:
            vectors = np.asarray(response.get_field_data(vector_request)[name])
            arrays["vectors"] = vectors
            magnitudes = np.linalg.norm(vectors, axis=1)
            record.update(
                {
                    "vector_field": scene["field"],
                    "vector_shape": [int(size) for size in vectors.shape],
                    # Magnitude extrema let the driver share or freeze a colour
                    # range for glyphs exactly as it does for contours.
                    "min": float(np.nanmin(magnitudes)),
                    "max": float(np.nanmax(magnitudes)),
                }
            )
        payloads.append({"record": record, "arrays": arrays})
    return payloads


def spatial_subsample_indices(mesh, stride: float) -> np.ndarray:
    """Deterministic 3D Poisson-disk greedy thinning enforcing pairwise distance >= ``stride``."""
    step = float(stride)
    if not math.isfinite(step) or step <= 0.0:
        die(f"spatial_stride must be a positive finite number, got {stride!r}")
    if mesh.n_cells == 0:
        return np.empty(0, dtype=int)
    centers = np.asarray(mesh.cell_centers().points, dtype=float)
    return _spatial_poisson_subsample(centers, step, seed=0)


def validate_stack_layers(scene: dict, base: Path) -> None:
    """Validate stack layer NPZ inputs and optional source consistency metadata."""
    layers = scene.get("layers") or []
    if not layers:
        die(f"scene {scene['name']!r}: stack needs a non-empty 'layers' list")
    meta_seen: dict[str, set[str]] = {}
    for index, layer in enumerate(layers):
        raw_npz = layer.get("npz")
        if not isinstance(raw_npz, str) or not raw_npz.strip():
            die(f"scene {scene['name']!r}: stack layer {index} missing 'npz' path")
        npz_path = (base / raw_npz).resolve()
        if not npz_path.is_file():
            die(f"scene {scene['name']!r}: stack layer {index} npz does not exist: {npz_path}")
        with np.load(npz_path) as handle:
            files = set(handle.files)
            for req in ("vertices", "connectivity"):
                if req not in files:
                    die(f"scene {scene['name']!r}: stack layer {index} missing {req!r} in {npz_path}")
            role = layer.get("role", "contour")
            if role != "wall":
                array_name = layer.get("array", "values")
                if array_name not in files:
                    die(f"scene {scene['name']!r}: stack layer {index} missing scalar array {array_name!r}")
                vals = np.asarray(handle[array_name], dtype=float)
                if not np.isfinite(vals).any():
                    die(f"scene {scene['name']!r}: stack layer {index} scalar array {array_name!r} has no finite samples")
        for key in ("time_or_set", "coordinate_system", "case_sha256", "data_sha256"):
            if key in layer and layer[key] is not None:
                meta_seen.setdefault(key, set()).add(str(layer[key]))
    if not scene.get("allow_mixed_source", False):
        for key, values in meta_seen.items():
            if len(values) > 1:
                die(
                    f"scene {scene['name']!r}: stack layers have inconsistent {key}: {sorted(values)} "
                    "(set allow_mixed_source=true to override)"
                )


def polydata(pv, vertices, connectivity):
    points = np.asarray(vertices).reshape(-1, 3)
    cells = np.asarray(connectivity)
    if cells.size == 0:
        return pv.PolyData()
    if cells[0] == 2:  # Fluent line cell in flattened connectivity
        return pv.PolyData(points, lines=cells)
    return pv.PolyData(points, faces=cells)


def bar_args(scene: dict, title: str) -> dict:
    """Vertical bar inset from the left edge: trailing newline keeps title clear of top tick.

    ``preset: "paper"`` mirrors the thesis layout: large left bar, title above it,
    eleven evenly spaced labels and two decimals.
    """
    paper = scene.get("preset") == "paper"
    scale = float(scene.get("font_scale", 1.0))
    padded_title = f"{title}\n" if title and not str(title).endswith("\n") else title
    args = {
        "title": padded_title,
        "vertical": True,
        "position_x": 0.06 if not paper else 0.14,
        "position_y": 0.18 if paper else 0.22,
        "height": 0.62 if paper else 0.54,
        "width": 0.075 if paper else 0.055,
        "title_font_size": int(round((14 if not paper else 20) * scale)),
        "label_font_size": int(round((12 if not paper else 16) * scale)),
        "fmt": scene.get("bar_format", "%.4g" if not paper else "%.2f"),
        "n_labels": int(scene.get("n_labels", 11 if paper else 6)),
    }
    return args


def auto_view(entry: dict, base: Path, kind: str) -> str:
    """A contour looks along the surface normal; a vector plot never does.

    Looking along a surface's thinnest axis is what keeps a planar contour from
    collapsing to a line. Arrows lie in the surface plane, so an oblique view
    keeps them visible.
    """
    if kind == "vector":
        return "isometric"
    low = [float("inf")] * 3
    high = [float("-inf")] * 3
    for record in entry["surfaces"]:
        with np.load(base / record["npz"]) as handle:
            points = np.asarray(handle["vertices"]).reshape(-1, 3)
        if not points.size:
            continue
        low = [min(a, float(b)) for a, b in zip(low, points.min(axis=0))]
        high = [max(a, float(b)) for a, b in zip(high, points.max(axis=0))]
    spans = [b - a for a, b in zip(low, high)]
    widest = max(spans)
    thinnest = int(np.argmin(spans))
    if widest <= 0 or spans[thinnest] > 0.02 * widest:
        return "isometric"
    return {0: "yz", 1: "xz", 2: "xy"}[thinnest]


def render(manifest: dict, base: Path, out: Path, formats: list[str]) -> dict:
    import pyvista as pv

    out.mkdir(parents=True, exist_ok=True)
    receipts = []
    for entry in manifest["scenes"]:
        scene = entry["scene"]
        kind = scene["kind"]
        size = scene.get("size") or DEFAULT_SIZE
        if scene.get("dpi") and scene.get("inches"):
            size = [
                round(float(scene["inches"][0]) * float(scene["dpi"])),
                round(float(scene["inches"][1]) * float(scene["dpi"])),
            ]
        plotter = pv.Plotter(off_screen=True, window_size=(int(size[0]), int(size[1])))
        plotter.set_background(scene.get("background", "white"))
        plotter.theme.font.color = scene.get("font_color", "black")
        cmap = scene.get("cmap", "viridis")
        _reject_banned_cmap(cmap)
        opacity = float(scene.get("opacity", 1.0))
        ranges = []
        drawn = 0
        policy = distribution_policy(scene)
        display_range = entry.get("range")
        range_source = entry.get("range_source") or ("data" if display_range is None else "explicit")
        surface_distributions = []
        pooled_finite = []
        pooled_coords = []
        pooled_associations = set()
        mesh_geometries = []
        welded_dups = 0
        outline_loops: int | None = None
        if kind == "stack":
            validate_stack_layers(scene, base)
            plotter.hide_axes()
            stack_modes: set[str] = set()
            for layer in scene.get("layers") or []:
                with np.load(base / layer["npz"]) as handle:
                    mesh = polydata(pv, handle["vertices"], handle["connectivity"])
                    role = layer.get("role", "contour")
                    if role == "wall":
                        plotter.add_mesh(
                            mesh,
                            color=layer.get("color", "#c8c8c8"),
                            opacity=float(layer.get("opacity", 0.28)),
                            show_edges=False,
                            lighting=bool(layer.get("lighting", True)),
                        )
                    else:
                        raw_values = np.asarray(handle[layer.get("array", "values")], dtype=float)
                        smooth = bool(layer.get("smooth", scene.get("smooth", True)))
                        clim = layer.get("range") or scene.get("range") or [
                            float(np.nanmin(raw_values)),
                            float(np.nanmax(raw_values)),
                        ]
                        ranges.append(list(clim))
                        layer_assoc = layer.get("association", "cell")
                        layer_coords = _sample_coords(mesh, layer_assoc, len(raw_values))
                        dist, finite = distribution_metrics(
                            raw_values, layer_assoc, policy, clim, "layer-range", layer.get("name") or layer["npz"],
                            coords=layer_coords,
                        )
                        surface_distributions.append(dist)
                        pooled_finite.append(finite)
                        if layer_coords is not None and len(layer_coords) == len(raw_values):
                            pooled_coords.append(layer_coords[np.isfinite(raw_values)])
                        pooled_associations.add(layer_assoc)
                        if smooth and len(raw_values) == mesh.n_cells and mesh.n_cells != mesh.n_points:
                            welded_dups += _count_duplicate_vertices(handle["vertices"])
                            plot_values = _area_weighted_cell_to_point(
                                handle["vertices"], handle["connectivity"], raw_values
                            )
                            pref = "point"
                            stack_modes.add("smooth-nodal (area-weighted cell-to-point)")
                        else:
                            plot_values = raw_values
                            pref = "point" if layer_assoc in ("node", "point") else "cell"
                            stack_modes.add("nodal" if pref == "point" else "flat-cell")
                        if bool(layer.get("show_outline", scene.get("show_outline", False))):
                            edges = _extract_boundary_outline(mesh)
                            outline_loops = (outline_loops or 0) + _outline_loop_count(edges)
                            if edges.n_cells:
                                plotter.add_mesh(
                                    edges,
                                    color=layer.get("outline_color", "#222222"),
                                    line_width=float(layer.get("outline_width", 1.5)),
                                    lighting=False,
                                )
                        show_bar = bool(layer.get("show_scalar_bar", scene.get("show_scalar_bar", True)))
                        layer_cmap = layer.get("cmap", scene.get("cmap", "viridis"))
                        _reject_banned_cmap(layer_cmap)
                        stack_kw: dict = {
                            "scalars": plot_values,
                            "preference": pref,
                            "cmap": layer_cmap,
                            "clim": clim,
                            "show_edges": False,
                            "lighting": False,
                            "interpolate_before_map": (pref == "point"),
                            "show_scalar_bar": show_bar,
                        }
                        if show_bar:
                            stack_kw["scalar_bar_args"] = bar_args(
                                {**scene, **layer},
                                layer.get("bar_title", scene.get("bar_title", "")),
                            )
                        plotter.add_mesh(mesh, **stack_kw)
                        drawn += 1
        contour_shading_modes: set[str] = set()
        for record in ([] if kind == "stack" else entry["surfaces"]):
            with np.load(base / record["npz"]) as handle:
                mesh = polydata(pv, handle["vertices"], handle["connectivity"])
                if kind == "mesh":
                    geom_info = _surface_mesh_geometry(handle["vertices"], handle["connectivity"])
                    geom_info["surface"] = record["surface"]
                    mesh_geometries.append(geom_info)
                    plotter.add_mesh(
                        mesh,
                        color=scene.get("color", "white"),
                        show_edges=bool(scene.get("edges", False)),
                        opacity=opacity,
                    )
                elif kind == "contour":
                    raw_values = np.asarray(handle[record.get("array", "values")], dtype=float)
                    clim = entry.get("range") or [
                        float(np.nanmin(raw_values)),
                        float(np.nanmax(raw_values)),
                    ]
                    ranges.append(list(clim))
                    title = scene.get("bar_title") or record.get("field") or scene.get("field", "")
                    if scene.get("lines", False):
                        if record.get("association") == "node":
                            mesh.point_data["value"] = raw_values
                        else:
                            mesh.point_data["value"] = _area_weighted_cell_to_point(
                                handle["vertices"], handle["connectivity"], raw_values
                            )
                        iso = mesh.contour(
                            isosurfaces=int(scene.get("isosurfaces", 20)), scalars="value"
                        )
                        iso_assoc = record.get("association", "cell")
                        iso_coords = _sample_coords(mesh, iso_assoc, len(raw_values))
                        dist, finite = distribution_metrics(
                            raw_values, iso_assoc, policy, clim, range_source, record["surface"],
                            coords=iso_coords,
                        )
                        surface_distributions.append(dist)
                        pooled_finite.append(finite)
                        if iso_coords is not None and len(iso_coords) == len(raw_values):
                            pooled_coords.append(iso_coords[np.isfinite(raw_values)])
                        pooled_associations.add(iso_assoc)
                        contour_shading_modes.add("isolines")
                        show_bar = bool(scene.get("show_scalar_bar", True))
                        iso_kw: dict = {
                            "cmap": cmap,
                            "clim": clim,
                            "show_edges": False,
                            "show_scalar_bar": show_bar,
                        }
                        if show_bar:
                            iso_kw["scalar_bar_args"] = bar_args(scene, title)
                        plotter.add_mesh(iso, **iso_kw)
                    else:
                        smooth = bool(scene.get("smooth", True))
                        raw_assoc = record.get("association", "cell")
                        surf_coords = _sample_coords(mesh, raw_assoc, len(raw_values))
                        dist, finite = distribution_metrics(
                            raw_values, raw_assoc, policy, clim, range_source, record["surface"],
                            coords=surf_coords,
                        )
                        surface_distributions.append(dist)
                        pooled_finite.append(finite)
                        if surf_coords is not None and len(surf_coords) == len(raw_values):
                            pooled_coords.append(surf_coords[np.isfinite(raw_values)])
                        pooled_associations.add(raw_assoc)
                        if smooth and len(raw_values) == mesh.n_cells and mesh.n_cells != mesh.n_points:
                            welded_dups += _count_duplicate_vertices(handle["vertices"])
                            plot_values = _area_weighted_cell_to_point(
                                handle["vertices"], handle["connectivity"], raw_values
                            )
                            preference = "point"
                            contour_shading_modes.add("smooth-nodal (area-weighted cell-to-point)")
                        else:
                            plot_values = raw_values
                            preference = "point" if raw_assoc in ("node", "point") else "cell"
                            contour_shading_modes.add("nodal" if preference == "point" else "flat-cell")
                        show_bar = bool(scene.get("show_scalar_bar", True))
                        cont_kw: dict = {
                            "scalars": plot_values,
                            "preference": preference,
                            "cmap": cmap,
                            "clim": clim,
                            "show_edges": bool(scene.get("edges", False)),
                            "line_width": float(scene.get("line_width", 1)),
                            "opacity": opacity,
                            "lighting": False,
                            "interpolate_before_map": (preference == "point"),
                            "show_scalar_bar": show_bar,
                        }
                        if show_bar:
                            cont_kw["scalar_bar_args"] = bar_args(scene, title)
                        plotter.add_mesh(mesh, **cont_kw)
                else:
                    vectors = np.asarray(handle["vectors"], dtype=float)
                    skip = max(1, int(scene.get("skip", 1)))
                    bounds = np.asarray(mesh.bounds).reshape(3, 2)
                    spans = bounds[:, 1] - bounds[:, 0]
                    diagonal = float(np.linalg.norm(spans))
                    spatial_stride = scene.get("spatial_stride")
                    if spatial_stride is not None:
                        if spatial_stride == "auto":
                            bins = float(scene.get("spatial_bins", 25))
                            if not math.isfinite(bins) or bins <= 0.0:
                                die(f"scene {scene['name']!r}: spatial_bins must be positive finite")
                            stride_val = (diagonal / bins) if diagonal > 0.0 else 1.0
                        else:
                            if isinstance(spatial_stride, bool):
                                die(f"scene {scene['name']!r}: spatial_stride must be a number or 'auto'")
                            stride_val = float(spatial_stride)
                        selected = spatial_subsample_indices(mesh, stride_val)
                        if skip > 1:
                            selected = selected[::skip]
                        sampling_method = "spatial-poisson"
                    else:
                        selected = np.arange(0, mesh.n_cells, skip, dtype=int)
                        sampling_method = "index-stride"
                    subset = mesh.extract_cells(selected)
                    sampled_vectors = vectors[selected].copy()
                    magnitudes = np.linalg.norm(sampled_vectors, axis=1)
                    if scene.get("in_plane", False) and spans.max() > 0.0:
                        thinnest = int(np.argmin(spans))
                        if spans[thinnest] <= 0.02 * spans.max():
                            orient_vectors = sampled_vectors.copy()
                            orient_vectors[:, thinnest] = 0.0
                        else:
                            orient_vectors = sampled_vectors
                    else:
                        orient_vectors = sampled_vectors
                    subset.cell_data["vectors"] = orient_vectors
                    subset.cell_data["magnitude"] = magnitudes
                    factor = scene.get("factor")
                    if factor is None:
                        typical = float(np.nanmedian(magnitudes)) or 1.0
                        fraction = float(scene.get("arrow_fraction", 0.18))
                        factor = fraction * diagonal / typical
                    glyphs = subset.glyph(
                        orient="vectors",
                        scale=bool(scene.get("scale_by_magnitude", False)),
                        factor=float(factor),
                        geom=pv.Arrow(),
                    )
                    clim = entry.get("range") or [
                        float(np.nanmin(magnitudes)),
                        float(np.nanmax(magnitudes)),
                    ]
                    ranges.append(list(clim))
                    colored = "magnitude" in glyphs.point_data or "magnitude" in glyphs.cell_data
                    vec_coords = np.asarray(subset.cell_centers().points, dtype=float)
                    dist, finite = distribution_metrics(
                        magnitudes, "cell", policy, clim if colored else None,
                        range_source if colored else "data", record["surface"],
                        coords=vec_coords,
                    )
                    dist["derived_field"] = "magnitude"
                    dist["sampling_method"] = sampling_method
                    dist["sampled_count"] = int(selected.size)
                    dist["in_plane"] = bool(scene.get("in_plane", False))
                    surface_distributions.append(dist)
                    pooled_finite.append(finite)
                    if len(vec_coords) == len(magnitudes):
                        pooled_coords.append(vec_coords[np.isfinite(magnitudes)])
                    pooled_associations.add("cell")
                    if scene.get("show_outline", False):
                        edges = _extract_boundary_outline(mesh)
                        outline_loops = (outline_loops or 0) + _outline_loop_count(edges)
                        if edges.n_cells:
                            plotter.add_mesh(edges, color="#222222", line_width=2.0, lighting=False)
                    show_bar = bool(scene.get("show_scalar_bar", True))
                    mesh_kw: dict = {
                        "lighting": False,
                        "scalars": "magnitude" if colored else None,
                        "cmap": cmap,
                        "clim": clim if colored else None,
                        "opacity": opacity,
                        "color": None if colored else scene.get("color", "black"),
                        "show_scalar_bar": show_bar,
                    }
                    if show_bar:
                        mesh_kw["scalar_bar_args"] = bar_args(scene, scene.get("bar_title", "magnitude"))
                    plotter.add_mesh(glyphs, **mesh_kw)
                drawn += 1
        if not drawn:
            die(f"scene {scene['name']!r} rendered nothing")
        if scene.get("triad"):
            plotter.add_axes()
        projection = scene.get("projection")
        if projection == "parallel":
            plotter.enable_parallel_projection()
        aa_used = None
        aa = scene.get("anti_aliasing")
        if isinstance(aa, str) and aa.strip():
            aa_req = aa.strip().lower()
            try:
                plotter.enable_anti_aliasing(aa_req)
                aa_used = aa_req
            except Exception:
                try:
                    plotter.enable_anti_aliasing("fxaa")
                    aa_used = "fxaa"
                except Exception:
                    aa_used = None
        ssao_used = False
        if scene.get("ssao"):
            plotter.enable_ssao()
            ssao_used = True
        edl_used = False
        if scene.get("edl"):
            plotter.enable_eye_dome_lighting()
            edl_used = True
        view = scene.get("view") or ("isometric" if kind == "stack" else auto_view(entry, base, kind))
        getattr(plotter, f"view_{view}")()
        plotter.reset_camera()
        if scene.get("up"):
            plotter.camera.up = tuple(scene["up"])
        elif kind == "stack":
            # The stack axis is +y; fit first, then make y the screen-up axis.
            plotter.camera.up = (0.0, 1.0, 0.0)
        if scene.get("camera_azimuth") is not None:
            plotter.camera.azimuth += float(scene["camera_azimuth"])
        if scene.get("camera_elevation") is not None:
            plotter.camera.elevation += float(scene["camera_elevation"])
        if scene.get("zoom"):
            plotter.camera.zoom(float(scene["zoom"]))
        if scene.get("title"):
            plotter.add_text(
                scene["title"],
                position="upper_left",
                font_size=12,
                color=scene.get("font_color", "black"),
            )
        transparent_bg = bool(scene.get("transparent_background", False))
        scale_factor = max(1, int(scene.get("scale_factor", 1)))
        files = []
        if "png" in formats:
            png = out / f"{scene['name']}.png"
            plotter.show(auto_close=False)
            plotter.screenshot(
                str(png),
                transparent_background=transparent_bg,
                scale=scale_factor,
            )
            files.append(png)
        for name in formats:
            if name == "png":
                continue
            target = out / f"{scene['name']}.{name}"
            plotter.save_graphic(str(target))
            files.append(target)
        plotter.close()
        if len(surface_distributions) == 1:
            pooled_record = {key: value for key, value in surface_distributions[0].items() if key != "surface"}
        elif pooled_finite:
            pooled_assoc = next(iter(pooled_associations)) if len(pooled_associations) == 1 else "mixed"
            pooled_pts = (
                np.concatenate(pooled_coords)
                if pooled_coords and len(pooled_coords) == len(pooled_finite)
                else None
            )
            pooled_record, _ = distribution_metrics(
                np.concatenate(pooled_finite),
                pooled_assoc,
                policy,
                display_range if display_range is not None and kind != "stack" else None,
                range_source,
                coords=pooled_pts,
            )
            pooled_record["non_finite_count"] = sum(row["non_finite_count"] for row in surface_distributions)
            pooled_record["total_count"] = pooled_record["finite_count"] + pooled_record["non_finite_count"]
        else:
            pooled_record = None
        if len(mesh_geometries) == 1:
            mesh_geom_out = {key: val for key, val in mesh_geometries[0].items() if key != "surface"}
        elif mesh_geometries:
            merged_types: dict[str, int] = {}
            for row in mesh_geometries:
                for ek, ev in row["element_types"].items():
                    merged_types[ek] = merged_types.get(ek, 0) + ev
            edge_bounds = [row["edge_length_range"] for row in mesh_geometries if row["edge_length_range"]]
            ar_rows = [row for row in mesh_geometries if row["face_aspect_ratio_max"] is not None]
            worst_row = max(ar_rows, key=lambda row: row["face_aspect_ratio_max"]) if ar_rows else None
            mesh_geom_out = {
                "vertex_count": sum(row["vertex_count"] for row in mesh_geometries),
                "face_count": sum(row["face_count"] for row in mesh_geometries),
                "element_types": merged_types,
                "edge_length_range": [
                    min(b[0] for b in edge_bounds),
                    max(b[1] for b in edge_bounds),
                ] if edge_bounds else None,
                "face_aspect_ratio_max": worst_row["face_aspect_ratio_max"] if worst_row else None,
                "worst_aspect_location": worst_row["worst_aspect_location"] if worst_row else None,
                "surfaces": mesh_geometries,
                "source": "surface-geometry-check",
                "note": "Geometric edge/aspect check only; not Fluent Orthogonal Quality or Skewness",
            }
        else:
            mesh_geom_out = None
        all_shading = stack_modes if kind == "stack" else contour_shading_modes
        shading_mode = (
            next(iter(all_shading))
            if len(all_shading) == 1
            else (sorted(all_shading) if all_shading else None)
        )
        receipt = {
            "scene": scene["name"],
            "kind": kind,
            "view": view,
            "projection": projection or "perspective",
            "anti_aliasing": aa_used,
            "ssao": ssao_used,
            "edl": edl_used,
            "transparent_background": transparent_bg,
            "show_scalar_bar": bool(scene.get("show_scalar_bar", True)),
            "files": [str(path) for path in files],
            "surfaces": [record["surface"] for record in entry["surfaces"]],
            "range": ranges[0] if ranges else None,
            "field": scene.get("field"),
            "bar_title": scene.get("bar_title"),
            "units": scene.get("units"),
            "shading_mode": shading_mode,
            "welded_duplicate_vertices": welded_dups,
            "outline_loops": outline_loops,
            "mesh_geometry": mesh_geom_out,
            "distribution": pooled_record,
            "distributions": surface_distributions,
            "distribution_policy": policy,
        }
        png = next((path for path in files if path.suffix == ".png"), None)
        if png is not None and scene.get("tight", False):
            from PIL import Image, ImageChops

            image = Image.open(png).convert("RGB")
            background = Image.new("RGB", image.size, (255, 255, 255))
            box = ImageChops.difference(image, background).getbbox()
            if box:
                margin = float(scene.get("tight_margin", 0.02))
                pad_x = int((box[2] - box[0]) * margin)
                pad_y = int((box[3] - box[1]) * margin)
                crop = (
                    max(box[0] - pad_x, 0),
                    max(box[1] - pad_y, 0),
                    min(box[2] + pad_x, image.width),
                    min(box[3] + pad_y, image.height),
                )
                image.crop(crop).save(png)
        if png is not None:
            from PIL import Image

            image = Image.open(png).convert("RGB")
            pixels = np.asarray(image)
            non_white = float(np.any(pixels < 250, axis=2).mean())
            receipt.update(
                {
                    "bytes": png.stat().st_size,
                    "width": image.width,
                    "height": image.height,
                    "non_white_fraction": non_white,
                }
            )
            if non_white < 0.10:
                receipt.setdefault("warnings", []).append("excessive_whitespace_sparse_canvas")
        receipts.append(receipt)
    report = {
        "schema_version": SCHEMA_VERSION,
        "tool": "scripts/fluent_viz_worker.py",
        "stage": "render",
        "renderer": f"PyVista {pv.__version__} / VTK offscreen",
        "inputs": {
            "case_sha256": manifest["case"]["sha256"],
            "data_sha256": manifest["data"]["sha256"],
        },
        "receipts": receipts,
    }
    (out / "render-receipt.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def cmd_probe(args: argparse.Namespace) -> int:
    case_path, data_path = inputs(args.case, args.data)
    module = contract()
    field_data = open_session(case_path, data_path).fields.field_data
    surfaces = sorted(field_data.surfaces().keys())
    scalars = sorted(field_data.scalar_fields().keys())
    report = {
        "case": str(case_path),
        "data": str(data_path),
        "core_version": core_version(),
        "contract": list(CONTRACT),
        "surfaces": surfaces,
        "surface_info": field_data.surfaces(),
        "scalar_fields": scalars,
        "vector_fields": field_data.vector_fields(),
    }
    if scalars and surfaces:
        field, surface = scalars[0], surfaces[0]
        try:
            request = module.ScalarFieldDataRequest(
                field_name=field, surfaces=[surface], node_value=False, boundary_value=False
            )
            values = np.asarray(field_data.get_field_data(request)[surface])
            report["capability_sample"] = {
                "surface": surface,
                "field": field,
                "count": int(values.size),
                "finite": int(np.isfinite(values).sum()),
                "min": float(np.nanmin(values)),
                "max": float(np.nanmax(values)),
            }
        except Exception as exc:  # noqa: BLE001 - reported, never hidden
            report["capability_sample"] = {
                "surface": surface,
                "field": field,
                "error": f"{type(exc).__name__}: {exc}",
            }
    print(json.dumps(report, indent=2, default=_json_default))
    return 0


def _json_default(value):
    return value.item() if isinstance(value, np.generic) else str(value)


def _is_2d_cff_case(case_path: Path) -> bool:
    """Return True when ``case_path`` is an HDF5 CFF case whose node coords are 2D."""
    if not case_path.name.lower().endswith(".h5"):
        return False
    try:
        import h5py

        with h5py.File(case_path, "r") as handle:
            coords = handle.get("meshes/1/nodes/coords")
            if coords is None:
                return False
            for key in coords.keys():
                ds = coords[key]
                if isinstance(ds, h5py.Dataset) and ds.ndim == 2:
                    return int(ds.shape[1]) == 2
    except Exception:
        return False
    return False


_CFF_2D_SCALAR_ALIASES: dict[str, str] = {
    "x-velocity": "SV_U",
    "y-velocity": "SV_V",
    "pressure": "SV_P",
    "static-pressure": "SV_P",
    "density": "SV_DENSITY",
    "turb-kinetic-energy": "SV_K",
    "specific-diss-rate": "SV_O",
    "viscosity-turb": "SV_MU_T",
    "viscosity-lam": "SV_MU_LAM",
}


def _read_2d_cell_scalar(dat_handle, field_name: str, n_cells: int) -> np.ndarray:
    """Read a 1D cell scalar (or derived velocity-magnitude) from a 2D CFF ``.dat.h5``."""
    cells_grp = dat_handle.get("results/1/phase-1/cells")
    if cells_grp is None:
        die("2D CFF data file has no 'results/1/phase-1/cells' group")

    def _load_raw(name: str) -> np.ndarray:
        grp = cells_grp.get(name)
        if grp is None:
            available = sorted(k for k in cells_grp.keys() if k != "fields")
            die(
                f"2D CFF field {name!r} not found in data file; "
                f"available cell fields: {available} (plus derived 'velocity-magnitude')"
            )
        ds = grp["1"] if "1" in grp else next(iter(grp.values()))
        arr = np.asarray(ds[:], dtype=float)
        if arr.ndim != 1 or int(arr.shape[0]) != n_cells:
            die(
                f"2D CFF field {name!r} has shape {arr.shape}, expected ({n_cells},)"
            )
        return arr

    if field_name == "velocity-magnitude":
        u = _load_raw("SV_U")
        v = _load_raw("SV_V")
        return np.hypot(u, v)
    canonical = _CFF_2D_SCALAR_ALIASES.get(field_name, field_name)
    return _load_raw(canonical)


def _fetch_2d_cff_vtk(case_path: Path, data_path: Path, scene: dict) -> list[dict]:
    """Extract 2D CFF polygon mesh via VTK and cell fields directly from ``data_path`` via h5py.

    Used when ``FileSession`` cannot read 2D cases because upstream
    ``ansys-fluent-core`` hardcodes ``vertices.reshape(-1, 3)``.
    """
    import h5py
    import pyvista as pv
    import vtk

    reader = vtk.vtkFLUENTCFFReader()
    reader.SetFileName(str(case_path))
    reader.DisableAllCellArrays()
    reader.Update()
    multi = pv.wrap(reader.GetOutput())
    grid = None
    for idx in range(multi.n_blocks):
        block = multi[idx]
        if block is not None and getattr(block, "n_cells", 0) > 0:
            grid = block
            break
    if grid is None:
        die(f"2D CFF reader found no cells in {case_path}")

    surf = grid.extract_surface()
    vertices = np.asarray(surf.points, dtype=float).reshape(-1)
    connectivity = np.asarray(surf.faces, dtype=np.int64).reshape(-1)
    n_cells = int(surf.n_cells)

    surfaces = list(scene["surfaces"])
    if not surfaces:
        surfaces = ["2d-domain"]

    payloads: list[dict] = []
    with h5py.File(data_path, "r") as dat_handle:
        for name in surfaces:
            arrays: dict[str, object] = {
                "vertices": vertices,
                "connectivity": connectivity,
            }
            record: dict[str, object] = {
                "surface": name,
                "vertex_count": int(vertices.size),
                "connectivity_count": int(connectivity.size),
            }
            if scene["kind"] == "contour":
                values = _read_2d_cell_scalar(dat_handle, str(scene["field"]), n_cells)
                arrays["values"] = values
                record.update(
                    {
                        "field": scene["field"],
                        "association": "cell",
                        "value_count": int(values.size),
                        "finite": int(np.isfinite(values).sum()),
                        "min": float(np.nanmin(values)),
                        "max": float(np.nanmax(values)),
                    }
                )
            elif scene["kind"] == "vector":
                u = _read_2d_cell_scalar(dat_handle, "SV_U", n_cells)
                v = _read_2d_cell_scalar(dat_handle, "SV_V", n_cells)
                vectors = np.column_stack([u, v, np.zeros(n_cells, dtype=float)])
                arrays["vectors"] = vectors
                magnitudes = np.linalg.norm(vectors, axis=1)
                record.update(
                    {
                        "vector_field": scene["field"],
                        "vector_shape": [int(size) for size in vectors.shape],
                        "min": float(np.nanmin(magnitudes)),
                        "max": float(np.nanmax(magnitudes)),
                    }
                )
            payloads.append({"record": record, "arrays": arrays})
    return payloads


class _FieldSource:
    """Extraction seam with two adapters: FileSession and 2D CFF VTK+h5py fallback."""

    def __init__(self, case_path: Path, data_path: Path):
        self.case_path = case_path
        self.data_path = data_path
        self.use_2d_fallback = _is_2d_cff_case(case_path)
        if self.use_2d_fallback:
            self.module = None
            self.field_data = None
        else:
            self.module = contract()
            self.field_data = open_session(case_path, data_path).fields.field_data

    def fetch(self, scene: dict) -> list[dict]:
        if self.use_2d_fallback:
            return _fetch_2d_cff_vtk(self.case_path, self.data_path, scene)
        known(self.field_data, scene)
        return fetch(self.field_data, scene, self.module)


def cmd_extract(args: argparse.Namespace) -> int:
    case_path, data_path = inputs(args.case, args.data)
    scenes = json.loads(Path(args.scene).read_text(encoding="utf-8"))
    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    source = _FieldSource(case_path, data_path)
    entries = []
    for scene in scenes:
        if scene["kind"] == "stack":
            entries.append({"scene": dict(scene), "surfaces": []})
            continue
        payloads = source.fetch(scene)
        records = []
        for payload in payloads:
            record = payload["record"]
            npz = out / f"{safe(scene['name'])}--{safe(record['surface'])}.npz"
            np.savez_compressed(npz, **payload["arrays"])
            record["npz"] = npz.name
            records.append(record)
        entries.append({"scene": dict(scene), "surfaces": records})
    route = (
        "vtkFLUENTCFFReader + h5py 2D fallback (FileSession lacks 2D reshape)"
        if source.use_2d_fallback
        else "ansys-fluent-core FileSession batch field_data"
    )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "tool": "scripts/fluent_viz_worker.py",
        "stage": "extract",
        "route": route,
        "core_version": core_version(),
        "case": {
            "path": str(case_path),
            "bytes": case_path.stat().st_size,
            "sha256": sha256(case_path),
        },
        "data": {
            "path": str(data_path),
            "bytes": data_path.stat().st_size,
            "sha256": sha256(data_path),
        },
        "scenes": entries,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps({"status": "ok", "manifest": str(out / "manifest.json")}))
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    manifest_path = Path(args.manifest).expanduser().resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    out = Path(args.out).expanduser().resolve() if args.out else manifest_path.parent
    formats = [item.strip().lower() for item in args.formats.split(",") if item.strip()]
    report = render(manifest, manifest_path.parent, out, formats or ["png"])
    print(json.dumps({"status": "ok", "receipt": str(out / "render-receipt.json"), "figures": report["receipts"]}, indent=2))
    return 0


def _extract_boundary_outline(mesh, tol: float = 1e-6):
    """Weld duplicate seam vertices on a clean copy before boundary-edge extraction."""
    return mesh.clean(tolerance=float(tol)).extract_feature_edges(
        boundary_edges=True,
        feature_edges=False,
        manifold_edges=False,
        non_manifold_edges=False,
    )


def _outline_loop_count(edges) -> int:
    """Count connected boundary edge loops extracted on a surface."""
    if edges.n_cells == 0:
        return 0
    conn = edges.connectivity()
    return int(conn.cell_data["RegionId"].max() + 1)


def _area_weighted_cell_to_point(pts: np.ndarray, flat_faces: np.ndarray, cell_values: np.ndarray) -> np.ndarray:
    """Area-weighted vertex averaging from cell-centered face values across welded seam vertices."""
    return _common_cell_to_point(
        np.asarray(pts, dtype=float).reshape(-1, 3),
        flat_faces,
        cell_values,
        fill_orphan_only=True,
    )


def _resolve_anim_frame_npzs(frame: dict, base: Path, scene: dict, idx: int, cache_dir: Path) -> tuple[list[Path], str]:
    if frame.get("npzs"):
        paths = []
        for raw in frame["npzs"]:
            p = Path(str(raw)).expanduser()
            p = p if p.is_absolute() else (base / p).resolve()
            if not p.is_file():
                die(f"animate frame {idx}: npz does not exist: {p}")
            paths.append(p)
        return paths, ", ".join(str(p) for p in paths)
    if frame.get("npz"):
        p = Path(str(frame["npz"])).expanduser()
        p = p if p.is_absolute() else (base / p).resolve()
        if not p.is_file():
            die(f"animate frame {idx}: npz does not exist: {p}")
        return [p], str(p)
    if frame.get("case") and frame.get("data"):
        case_path, data_path = inputs(str(frame["case"]), str(frame["data"]))
        source = _FieldSource(case_path, data_path)
        payloads = source.fetch(scene)
        cache_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for payload in payloads:
            surf = payload["record"]["surface"]
            npz_path = cache_dir / f"frame_{idx:04d}--{safe(surf)}.npz"
            np.savez_compressed(npz_path, **payload["arrays"])
            paths.append(npz_path)
        return paths, f"{case_path.name} / {data_path.name}"
    die(f"animate frame {idx}: must provide 'npz'/'npzs' or both 'case' and 'data'")


def _frame_range(npz_paths: list[Path], scene: dict) -> tuple[float, float] | None:
    kind = scene["kind"]
    if kind == "mesh":
        return None
    mins, maxs = [], []
    for path in npz_paths:
        with np.load(path) as handle:
            if kind == "contour":
                vals = np.asarray(handle[scene.get("array", "values")], dtype=float)
            else:
                vecs = np.asarray(handle["vectors"], dtype=float)
                vals = np.linalg.norm(vecs, axis=1)
        finite = vals[np.isfinite(vals)]
        if finite.size:
            mins.append(float(finite.min()))
            maxs.append(float(finite.max()))
    if not mins:
        die(f"animate: no finite samples in {[str(p) for p in npz_paths]}")
    return min(mins), max(maxs)


def cmd_animate(args: argparse.Namespace) -> int:
    from PIL import Image
    import pyvista as pv

    spec_path = Path(args.spec).expanduser().resolve()
    if not spec_path.is_file():
        die(f"animation spec does not exist: {spec_path}")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    base = spec_path.parent
    out = Path(args.out).expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)

    anim_kind = spec.get("animation_kind")
    if anim_kind not in ("transient", "camera-orbit", "parameter-sweep"):
        die(f"animation_kind must be transient, camera-orbit, or parameter-sweep, got {anim_kind!r}")
    name = str(spec.get("name") or "").strip()
    if not name:
        die("animate: non-empty 'name' is required")
    scene = spec.get("scene")
    if not isinstance(scene, dict) or scene.get("kind") not in ("contour", "vector", "mesh"):
        die("animate: 'scene' must be an object with kind contour, vector, or mesh")
    scene = {**scene, "name": name}
    duration_ms = int(spec.get("duration_ms", 250))
    loop = int(spec.get("loop", 0))
    if duration_ms <= 0 or loop < 0:
        die("animate: duration_ms must be > 0 and loop >= 0")

    cache_dir = out / "_frames_npz"
    render_jobs: list[dict] = []
    if anim_kind == "transient":
        frames = spec.get("frames") or []
        if len(frames) < 2:
            die("transient animation requires at least 2 frames")
        prev_t: float | None = None
        for idx, frame in enumerate(frames):
            t_val = frame.get("time_s")
            if isinstance(t_val, bool) or not isinstance(t_val, (int, float)) or not math.isfinite(float(t_val)):
                die(f"transient frame {idx}: finite numeric 'time_s' is required")
            t_float = float(t_val)
            if prev_t is not None and t_float <= prev_t:
                die(f"transient frame {idx}: time_s must be strictly increasing ({t_float} <= {prev_t})")
            prev_t = t_float
            npzs, src = _resolve_anim_frame_npzs(frame, base, scene, idx, cache_dir)
            render_jobs.append({
                "index": idx,
                "npzs": npzs,
                "source": src,
                "time_s": t_float,
                "label": str(frame.get("label") or f"t = {t_float:g} s"),
                "azimuth": None,
                "elevation": None,
            })
    elif anim_kind == "parameter-sweep":
        frames = spec.get("frames") or []
        if len(frames) < 2:
            die("parameter-sweep animation requires at least 2 frames")
        for idx, frame in enumerate(frames):
            label = str(frame.get("label") or "").strip()
            if not label:
                die(f"parameter-sweep frame {idx}: non-empty 'label' is required")
            npzs, src = _resolve_anim_frame_npzs(frame, base, scene, idx, cache_dir)
            render_jobs.append({
                "index": idx,
                "npzs": npzs,
                "source": src,
                "time_s": None,
                "label": label,
                "azimuth": None,
                "elevation": None,
            })
    else:  # camera-orbit
        steps = int(spec.get("azimuth_steps", 12))
        if steps < 2:
            die("camera-orbit animation requires azimuth_steps >= 2")
        elev = float(spec.get("elevation_deg", 20.0))
        start_az = float(spec.get("start_azimuth_deg", 0.0))
        frames = spec.get("frames") or []
        source_frame = spec.get("frame") or (frames[0] if len(frames) == 1 else {k: spec[k] for k in ("npz", "npzs", "case", "data") if k in spec})
        if len(frames) > 1:
            die("camera-orbit animation operates on a single steady frame")
        npzs, src = _resolve_anim_frame_npzs(source_frame, base, scene, 0, cache_dir)
        for idx in range(steps):
            az = start_az + idx * (360.0 / steps)
            render_jobs.append({
                "index": idx,
                "npzs": npzs,
                "source": src,
                "time_s": None,
                "label": str(spec.get("label_prefix") or "steady view orbit") + f" | az = {az:.1f} deg",
                "azimuth": az,
                "elevation": elev,
            })

    kind = scene["kind"]
    explicit_range = _display_bounds(scene.get("range"))
    if explicit_range is not None:
        frozen_range: list[float] | None = [explicit_range[0], explicit_range[1]]
        range_source = "explicit"
    elif spec.get("allow_dynamic_range", False) or kind == "mesh":
        frozen_range = None
        range_source = "dynamic" if kind != "mesh" else "none"
    else:
        frame_bounds = [_frame_range(job["npzs"], scene) for job in render_jobs]
        valid = [b for b in frame_bounds if b is not None]
        frozen_range = [min(b[0] for b in valid), max(b[1] for b in valid)]
        range_source = "frozen-global"

    size = scene.get("size") or DEFAULT_SIZE
    if scene.get("dpi") and scene.get("inches"):
        size = [round(float(scene["inches"][0]) * float(scene["dpi"])), round(float(scene["inches"][1]) * float(scene["dpi"]))]
    cmap = scene.get("cmap", "viridis")
    _reject_banned_cmap(cmap)
    opacity = float(scene.get("opacity", 1.0))
    view = scene.get("view") or "isometric"
    smooth = bool(scene.get("smooth", True))
    shading_mode = "smooth-nodal (area-weighted cell-to-point)" if (smooth and kind == "contour") else ("flat-cell" if kind == "contour" else kind)

    frame_receipts: list[dict] = []
    pil_images: list[Image.Image] = []
    for job in render_jobs:
        idx = job["index"]
        plotter = pv.Plotter(off_screen=True, window_size=(int(size[0]), int(size[1])))
        plotter.set_background(scene.get("background", "white"))
        plotter.theme.font.color = scene.get("font_color", "black")
        frame_clim = frozen_range
        if frame_clim is None and kind != "mesh":
            b = _frame_range(job["npzs"], scene)
            frame_clim = [b[0], b[1]] if b is not None else None
        frame_dups = 0
        frame_loops: int | None = None
        for npz_path in job["npzs"]:
            with np.load(npz_path) as handle:
                mesh = polydata(pv, handle["vertices"], handle["connectivity"])
                if kind == "mesh":
                    plotter.add_mesh(mesh, color=scene.get("color", "white"), show_edges=bool(scene.get("edges", False)), opacity=opacity)
                elif kind == "contour":
                    values = np.asarray(handle[scene.get("array", "values")], dtype=float)
                    if smooth and len(values) == mesh.n_cells and mesh.n_cells != mesh.n_points:
                        frame_dups += _count_duplicate_vertices(handle["vertices"])
                        values = _area_weighted_cell_to_point(
                            np.asarray(handle["vertices"], dtype=float),
                            np.asarray(handle["connectivity"], dtype=int),
                            values,
                        )
                        pref = "point"
                    elif len(values) == mesh.n_points and mesh.n_points != mesh.n_cells:
                        pref = "point"
                    else:
                        pref = "cell"
                    plotter.add_mesh(
                        mesh,
                        scalars=values,
                        preference=pref,
                        cmap=cmap,
                        clim=frame_clim,
                        show_edges=bool(scene.get("edges", False)),
                        opacity=opacity,
                        lighting=False,
                        interpolate_before_map=(pref == "point"),
                        scalar_bar_args=bar_args(scene, scene.get("bar_title") or scene.get("field", "")),
                    )
                    if scene.get("show_outline", True):
                        edges = _extract_boundary_outline(mesh)
                        frame_loops = (frame_loops or 0) + _outline_loop_count(edges)
                        if edges.n_cells:
                            plotter.add_mesh(edges, color="#222222", line_width=2.0, lighting=False)
                else:
                    vectors = np.asarray(handle["vectors"], dtype=float)
                    skip = max(1, int(scene.get("skip", 1)))
                    selected = np.arange(0, mesh.n_cells, skip, dtype=int)
                    subset = mesh.extract_cells(selected)
                    mags = np.linalg.norm(vectors[selected], axis=1)
                    subset.cell_data["vectors"] = vectors[selected]
                    subset.cell_data["magnitude"] = mags
                    bounds = np.asarray(mesh.bounds).reshape(3, 2)
                    diag = float(np.linalg.norm(bounds[:, 1] - bounds[:, 0]))
                    typical = float(np.nanmedian(mags)) or 1.0
                    factor = float(scene.get("factor") or (float(scene.get("arrow_fraction", 0.18)) * diag / typical))
                    glyphs = subset.glyph(orient="vectors", scale=bool(scene.get("scale_by_magnitude", False)), factor=factor, geom=pv.Arrow())
                    plotter.add_mesh(
                        glyphs,
                        lighting=False,
                        scalars="magnitude",
                        cmap=cmap,
                        clim=frame_clim,
                        opacity=opacity,
                        scalar_bar_args=bar_args(scene, scene.get("bar_title", "magnitude")),
                    )
        getattr(plotter, f"view_{view}")()
        plotter.reset_camera()
        if scene.get("up"):
            plotter.camera.up = tuple(scene["up"])
        if job["elevation"] is not None:
            plotter.camera.elevation = job["elevation"]
        if job["azimuth"] is not None:
            plotter.camera.azimuth = job["azimuth"]
        zoom = scene.get("zoom")
        if zoom is not None:
            plotter.camera.zoom(float(zoom))
        else:
            plotter.camera.zoom(1.18)
        plotter.add_text(job["label"], position="upper_left", font_size=12, color=scene.get("font_color", "black"))
        png_path = out / f"{name}_frame_{idx:04d}.png"
        plotter.show(screenshot=str(png_path), auto_close=False)
        plotter.close()

        img = Image.open(png_path).convert("RGB")
        pil_images.append(img)
        frame_receipts.append({
            "index": idx,
            "png": str(png_path),
            "label": job["label"],
            "time_s": job["time_s"],
            "source": job["source"],
            "range": frame_clim,
            "width": img.width,
            "height": img.height,
            "bytes": png_path.stat().st_size,
            "welded_duplicate_vertices": frame_dups,
            "outline_loops": frame_loops,
        })

    gif_path = out / f"{name}.gif"
    pal_img = _build_gif_palette_image(cmap) if kind != "mesh" else None
    gif_frames = []
    for img in pil_images:
        if pal_img is not None:
            gif_frames.append(img.quantize(palette=pal_img, dither=Image.Dither.FLOYDSTEINBERG))
        else:
            gif_frames.append(img.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG))
    gif_frames[0].save(
        gif_path,
        save_all=True,
        append_images=gif_frames[1:],
        duration=duration_ms,
        loop=loop,
        disposal=2,
    )
    receipt = {
        "schema_version": SCHEMA_VERSION,
        "tool": "scripts/fluent_viz_worker.py",
        "stage": "animate",
        "animation_kind": anim_kind,
        "name": name,
        "gif": str(gif_path),
        "gif_bytes": gif_path.stat().st_size,
        "frame_count": len(frame_receipts),
        "duration_ms": duration_ms,
        "loop": loop,
        "color_range": frozen_range,
        "range_source": range_source,
        "shading_mode": shading_mode,
        "frames": frame_receipts,
    }
    (out / "animation-receipt.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"status": "ok", "gif": str(gif_path), "receipt": str(out / "animation-receipt.json"), "frame_count": len(frame_receipts)}, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Field extraction and rendering worker.")
    sub = parser.add_subparsers(dest="command", required=True)

    probe = sub.add_parser("probe")
    probe.add_argument("--case", required=True)
    probe.add_argument("--data", required=True)
    probe.set_defaults(func=cmd_probe)

    extract = sub.add_parser("extract")
    extract.add_argument("--case", required=True)
    extract.add_argument("--data", required=True)
    extract.add_argument("--scene", required=True)
    extract.add_argument("--out", required=True)
    extract.set_defaults(func=cmd_extract)

    render_cmd = sub.add_parser("render")
    render_cmd.add_argument("--manifest", required=True)
    render_cmd.add_argument("--out", default=None)
    render_cmd.add_argument("--formats", default="png")
    render_cmd.set_defaults(func=cmd_render)

    anim_cmd = sub.add_parser("animate")
    anim_cmd.add_argument("--spec", required=True)
    anim_cmd.add_argument("--out", required=True)
    anim_cmd.set_defaults(func=cmd_animate)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())

"""Standard offline CFD velocity diagnostic operators: section uniformity, flow angle, and line sampling.

Case-agnostic Phase 2B operators adhering to the v2 post-processing contract:
- Pure geometric & numerical reductions verified on hand-calculable samples.
- Strict finite checks, near-zero guards (never divide by zero), and explicit sign/unit conventions.
- Non-overwriting output under ``<run>/derived/ops/<op_id>/`` with input SHA-256 fingerprints.
- Read-only on source ``.cas.h5`` / ``.dat.h5`` files; zero Fluent session or license required.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

VELOCITY_COMPONENTS = ("SV_U", "SV_V", "SV_W")


def _now_utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _file_record(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    st = resolved.stat()
    return {
        "path": str(resolved),
        "size": int(st.st_size),
        "mtime_ns": int(st.st_mtime_ns),
        "sha256": _sha256(resolved),
    }


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (bool, str)) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if hasattr(value, "item"):
        return _json_safe(value.item())
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _save_json_exclusive(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as handle:
        json.dump(_json_safe(payload), handle, indent=2, ensure_ascii=False, allow_nan=False)
        handle.write("\n")


def _validate_op_id(op_id: str) -> str:
    if not op_id or not all(ch.isascii() and (ch.isalnum() or ch in "-_") for ch in op_id):
        raise ValueError(f"op_id must use ASCII letters, digits, hyphens or underscores: {op_id!r}")
    return op_id


def _orthonormal_plane_basis(normal: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return unit vectors (e1, e2, n_hat) forming a right-handed basis."""
    vec = np.asarray(normal, dtype=float).reshape(3)
    if not np.isfinite(vec).all():
        raise ValueError("plane normal must be finite")
    norm = float(np.linalg.norm(vec))
    if norm <= 0.0:
        raise ValueError("plane normal must be non-zero")
    n_hat = vec / norm
    ref = np.array([1.0, 0.0, 0.0]) if abs(n_hat[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    e1 = np.cross(n_hat, ref)
    e1 = e1 / float(np.linalg.norm(e1))
    e2 = np.cross(n_hat, e1)
    return e1, e2, n_hat


def section_velocity_metrics(
    vertices: Any,
    connectivity: Any,
    velocity_xyz: Any,
    *,
    normal: Any | None = None,
    planarity_m: float = 5e-5,
    speed_floor_m_s: float = 0.1,
    near_zero_m_s: float = 1e-3,
    angle_limit_deg: float = 15.0,
) -> tuple[dict[str, Any], dict[str, np.ndarray]]:
    """Compute area-weighted & equal-weighted velocity uniformity and flow-angle metrics on a planar section.

    Conventions:
    - ``u_n = u · n_hat`` (axial velocity along unit normal ``n_hat``, m/s).
    - ``angle_deg = degrees(atan2(|u_t|, u_n))`` in ``[0, 180]`` deg, where ``0`` is aligned with ``n_hat``
      and ``> 90`` indicates backflow (``u_n < 0``).
    - Area-weighted uniformity index:
      ``gamma = 1 - sum(|v_i - v_mean| * A_i) / (2 * |v_mean| * sum(A_i))``.
    - Near-zero guard: when ``|mean| <= near_zero_m_s``, relative metrics (RSD, uniformity index) are ``None``
      with an explicit reason string rather than dividing by zero.
    """
    pts = np.asarray(vertices, dtype=float).reshape(-1, 3)
    conn = np.asarray(connectivity)
    vel = np.asarray(velocity_xyz, dtype=float)
    if (
        len(pts) == 0
        or vel.ndim != 2
        or vel.shape[1] != 3
        or len(vel) == 0
        or not np.isfinite(pts).all()
        or not np.isfinite(vel).all()
    ):
        raise ValueError("need finite 3D vertices and finite (N, 3) velocity vectors")
    if conn.ndim != 1 or not np.issubdtype(conn.dtype, np.integer):
        raise ValueError("expected flattened integer polygon connectivity")
    if not math.isfinite(planarity_m) or planarity_m <= 0:
        raise ValueError("planarity_m must be positive and finite")
    if not math.isfinite(near_zero_m_s) or near_zero_m_s <= 0:
        raise ValueError("near_zero_m_s must be positive and finite")
    if not math.isfinite(speed_floor_m_s) or speed_floor_m_s < 0:
        raise ValueError("speed_floor_m_s must be non-negative and finite")

    origin = pts.mean(axis=0)
    if normal is None:
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        axis = int(np.argmin(hi - lo))
        n_vec = np.zeros(3, dtype=float)
        n_vec[axis] = 1.0
        normal_source = f"auto-axis-{'xyz'[axis]}"
    else:
        n_vec = np.asarray(normal, dtype=float).reshape(3)
        normal_source = "explicit"

    e1, e2, n_hat = _orthonormal_plane_basis(n_vec)
    rel = pts - origin
    plane_offsets = rel @ n_hat
    normal_span_m = float(plane_offsets.max() - plane_offsets.min())
    if normal_span_m > planarity_m:
        raise ValueError(
            f"section is not planar within {planarity_m} m along normal {n_hat.tolist()}: span={normal_span_m}"
        )

    proj = np.column_stack((rel @ e1, rel @ e2))
    n_faces = len(vel)
    areas = np.empty(n_faces, dtype=float)
    centroids = np.empty((n_faces, 3), dtype=float)
    offset = 0
    for face in range(n_faces):
        if offset >= len(conn):
            raise ValueError("fewer geometric faces than velocity samples")
        n_verts = int(conn[offset])
        ids = conn[offset + 1 : offset + 1 + n_verts]
        if n_verts < 3 or len(ids) != n_verts or ids.min() < 0 or ids.max() >= len(pts):
            raise ValueError(f"invalid polygon connectivity at face {face}")
        poly2d = proj[ids]
        nxt = np.roll(poly2d, -1, axis=0)
        cross = poly2d[:, 0] * nxt[:, 1] - poly2d[:, 1] * nxt[:, 0]
        twice_signed = float(cross.sum())
        if not math.isfinite(twice_signed) or twice_signed == 0.0:
            raise ValueError(f"zero or invalid geometric area at face {face}")
        areas[face] = abs(twice_signed) / 2.0
        c2d = ((poly2d + nxt) * cross[:, None]).sum(axis=0) / (3.0 * twice_signed)
        mean_n = float(plane_offsets[ids].mean())
        centroids[face] = origin + c2d[0] * e1 + c2d[1] * e2 + mean_n * n_hat
        offset += n_verts + 1
    if offset != len(conn):
        raise ValueError("more geometric faces than velocity samples")

    total_area = float(areas.sum())
    weights = areas / total_area
    axial = vel @ n_hat
    tangential = np.hypot(vel @ e1, vel @ e2)
    speed = np.linalg.norm(vel, axis=1)
    angle_deg = np.degrees(np.arctan2(tangential, axial))

    axial_area_mean = float(np.dot(weights, axial))
    axial_equal_mean = float(axial.mean())
    axial_area_std = float(math.sqrt(max(0.0, float(np.dot(weights, (axial - axial_area_mean) ** 2)))))

    speed_area_mean = float(np.dot(weights, speed))
    speed_equal_mean = float(speed.mean())
    speed_area_std = float(math.sqrt(max(0.0, float(np.dot(weights, (speed - speed_area_mean) ** 2)))))

    if abs(axial_area_mean) <= near_zero_m_s:
        rsd_axial_area_pct = None
        uniformity_index_axial = None
        axial_near_zero_reason = f"|axial_area_mean| <= near_zero_m_s ({near_zero_m_s} m/s)"
    else:
        rsd_axial_area_pct = float(100.0 * axial_area_std / abs(axial_area_mean))
        uniformity_index_axial = float(
            1.0 - float(np.dot(weights, np.abs(axial - axial_area_mean))) / (2.0 * abs(axial_area_mean))
        )
        axial_near_zero_reason = None

    if speed_area_mean <= near_zero_m_s:
        rsd_speed_area_pct = None
        uniformity_index_speed = None
        speed_near_zero_reason = f"speed_area_mean <= near_zero_m_s ({near_zero_m_s} m/s)"
    else:
        rsd_speed_area_pct = float(100.0 * speed_area_std / speed_area_mean)
        uniformity_index_speed = float(
            1.0 - float(np.dot(weights, np.abs(speed - speed_area_mean))) / (2.0 * speed_area_mean)
        )
        speed_near_zero_reason = None

    valid_angle = speed > speed_floor_m_s
    angle_max_valid = float(angle_deg[valid_angle].max()) if valid_angle.any() else None

    stats = {
        "faces": int(n_faces),
        "area_m2": total_area,
        "normal_unit": n_hat.tolist(),
        "normal_source": normal_source,
        "normal_span_m": normal_span_m,
        "units": {"velocity": "m/s", "area": "m^2", "length": "m", "angle": "deg"},
        "thresholds": {
            "planarity_m": float(planarity_m),
            "speed_floor_m_s": float(speed_floor_m_s),
            "near_zero_m_s": float(near_zero_m_s),
            "angle_limit_deg": float(angle_limit_deg),
        },
        "axial_area_mean_m_s": axial_area_mean,
        "axial_equal_mean_m_s": axial_equal_mean,
        "axial_min_m_s": float(axial.min()),
        "axial_max_m_s": float(axial.max()),
        "axial_area_std_m_s": axial_area_std,
        "rsd_axial_area_pct": rsd_axial_area_pct,
        "uniformity_index_axial": uniformity_index_axial,
        "axial_near_zero_reason": axial_near_zero_reason,
        "speed_area_mean_m_s": speed_area_mean,
        "speed_equal_mean_m_s": speed_equal_mean,
        "speed_min_m_s": float(speed.min()),
        "speed_max_m_s": float(speed.max()),
        "speed_area_std_m_s": speed_area_std,
        "rsd_speed_area_pct": rsd_speed_area_pct,
        "uniformity_index_speed": uniformity_index_speed,
        "speed_near_zero_reason": speed_near_zero_reason,
        "angle_area_mean_deg": float(np.dot(weights, angle_deg)),
        "angle_equal_mean_deg": float(angle_deg.mean()),
        "angle_max_valid_deg": angle_max_valid,
        "angle_valid_faces": int(valid_angle.sum()),
        "angle_above_limit_area_fraction": float(weights[angle_deg > angle_limit_deg].sum()),
        "backflow_area_fraction": float(weights[axial < 0.0].sum()),
        "backflow_face_fraction": float((axial < 0.0).mean()),
    }
    per_face = {
        "centroids_m": centroids,
        "areas_m2": areas,
        "axial_m_s": axial,
        "speed_m_s": speed,
        "angle_deg": angle_deg,
    }
    return stats, per_face


def line_sample_dataset(
    dataset: Any,
    point_a: Any,
    point_b: Any,
    n_points: int,
    *,
    fields: list[str] | tuple[str, ...],
    normal: Any | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Sample scalar/vector fields along a straight line segment in a PyVista/VTK dataset.

    Out-of-domain samples (``vtkValidPointMask == 0``) are marked ``valid=False`` and stored as ``NaN``
    (never zero-filled). Cell-associated fields are sampled directly without smoothing unless already
    point-associated, and the exact source association is recorded.
    """
    pa = np.asarray(point_a, dtype=float).reshape(3)
    pb = np.asarray(point_b, dtype=float).reshape(3)
    if not (np.isfinite(pa).all() and np.isfinite(pb).all()):
        raise ValueError("point_a and point_b must be finite 3D coordinates")
    length = float(np.linalg.norm(pb - pa))
    if length <= 0.0:
        raise ValueError("point_a and point_b must be distinct points")
    if not isinstance(n_points, int) or isinstance(n_points, bool) or n_points < 2:
        raise ValueError("n_points must be an integer >= 2")
    requested = [str(f) for f in fields]
    if not requested:
        raise ValueError("at least one field must be requested for line sampling")

    associations: dict[str, str] = {}
    for name in requested:
        if name in dataset.cell_data:
            associations[name] = "cell"
        elif name in dataset.point_data:
            associations[name] = "point"
        else:
            raise ValueError(
                f"field {name!r} not found in dataset (cell={list(dataset.cell_data.keys())}, "
                f"point={list(dataset.point_data.keys())})"
            )

    sampled = dataset.sample_over_line(pa.tolist(), pb.tolist(), resolution=n_points - 1)
    pts = np.asarray(sampled.points, dtype=float)
    mask_raw = sampled.point_data.get("vtkValidPointMask")
    if mask_raw is None:
        valid = np.ones(len(pts), dtype=bool)
    else:
        valid = np.asarray(mask_raw, dtype=float) > 0.5
    s_m = np.linalg.norm(pts - pa[None, :], axis=1)
    s_norm = s_m / length

    extracted: dict[str, np.ndarray] = {}
    for name in requested:
        arr = np.asarray(sampled.point_data[name], dtype=float)
        if arr.ndim == 1:
            arr = arr.copy()
            arr[~valid] = np.nan
        else:
            arr = arr.copy()
            arr[~valid, :] = np.nan
        extracted[name] = arr

    has_vel_components = all(c in extracted for c in VELOCITY_COMPONENTS)
    vel_xyz = None
    if has_vel_components:
        vel_xyz = np.column_stack([extracted[c] for c in VELOCITY_COMPONENTS])
    elif "velocity" in extracted and extracted["velocity"].ndim == 2 and extracted["velocity"].shape[1] == 3:
        vel_xyz = extracted["velocity"]

    n_hat = None
    if normal is not None:
        _, _, n_hat = _orthonormal_plane_basis(normal)

    rows: list[dict[str, Any]] = []
    for i in range(len(pts)):
        row: dict[str, Any] = {
            "index": i,
            "s_m": float(s_m[i]),
            "s_norm": float(s_norm[i]),
            "x_m": float(pts[i, 0]),
            "y_m": float(pts[i, 1]),
            "z_m": float(pts[i, 2]),
            "valid": bool(valid[i]),
        }
        for name in requested:
            arr = extracted[name]
            if arr.ndim == 1:
                row[name] = float(arr[i]) if valid[i] and math.isfinite(arr[i]) else None
            else:
                for comp in range(arr.shape[1]):
                    v = float(arr[i, comp])
                    row[f"{name}_{comp}"] = v if valid[i] and math.isfinite(v) else None
        if vel_xyz is not None:
            v = vel_xyz[i]
            if valid[i] and np.isfinite(v).all():
                spd = float(np.linalg.norm(v))
                row["speed_m_s"] = spd
                if n_hat is not None:
                    u_n = float(np.dot(v, n_hat))
                    u_t = float(math.sqrt(max(0.0, spd * spd - u_n * u_n)))
                    row["axial_m_s"] = u_n
                    row["flow_angle_deg"] = float(math.degrees(math.atan2(u_t, u_n)))
            else:
                row["speed_m_s"] = None
                if n_hat is not None:
                    row["axial_m_s"] = None
                    row["flow_angle_deg"] = None
        rows.append(row)

    valid_count = int(valid.sum())
    field_stats: dict[str, Any] = {}
    for name in requested:
        arr = extracted[name]
        if arr.ndim == 1:
            fin = arr[valid & np.isfinite(arr)]
            field_stats[name] = {
                "association": associations[name],
                "finite_count": int(fin.size),
                "min": float(fin.min()) if fin.size else None,
                "max": float(fin.max()) if fin.size else None,
                "mean": float(fin.mean()) if fin.size else None,
            }

    summary = {
        "point_a_m": pa.tolist(),
        "point_b_m": pb.tolist(),
        "line_length_m": length,
        "n_points": int(len(pts)),
        "valid_points": valid_count,
        "out_of_domain_points": int(len(pts) - valid_count),
        "fields": requested,
        "field_associations": associations,
        "normal_unit": n_hat.tolist() if n_hat is not None else None,
        "field_stats": field_stats,
    }
    return summary, rows


def _extract_poly_connectivity(polydata: Any) -> tuple[np.ndarray, np.ndarray]:
    """Extract (vertices, flattened_connectivity) from a PyVista PolyData surface."""
    vertices = np.asarray(polydata.points, dtype=float)
    faces = np.asarray(polydata.faces, dtype=np.int64)
    return vertices, faces


def _select_fluid_block(multiblock: Any, zone_name: str | None) -> tuple[str, Any]:
    """Select one 3D volumetric fluid block from a vtkFLUENTCFFReader MultiBlock."""
    import pyvista as pv

    candidates: list[tuple[str, Any]] = []
    for idx in range(len(multiblock)):
        block = multiblock[idx]
        if block is None or block.n_cells == 0:
            continue
        name = multiblock.get_block_name(idx) or f"block_{idx}"
        if isinstance(block, pv.UnstructuredGrid):
            candidates.append((name, block))
    if not candidates:
        raise ValueError("no non-empty UnstructuredGrid fluid block found in CFF dataset")
    if zone_name is not None:
        matches = [(n, b) for n, b in candidates if n == zone_name]
        if len(matches) != 1:
            raise ValueError(
                f"zone {zone_name!r} did not uniquely match fluid blocks {[n for n, _ in candidates]}"
            )
        return matches[0]
    if len(candidates) == 1:
        return candidates[0]
    raise ValueError(
        f"multiple fluid blocks found {[n for n, _ in candidates]}; pass --zone explicitly"
    )


def load_cff_fluid_block(
    case_path: Path,
    *,
    zone_name: str | None = None,
    arrays: tuple[str, ...] = ("SV_P", "SV_U", "SV_V", "SV_W"),
) -> tuple[str, Any, dict[str, Any]]:
    """Read only requested cell arrays from a Fluent CFF pair via vtkFLUENTCFFReader."""
    import pyvista as pv
    import vtk

    reader = vtk.vtkFLUENTCFFReader()
    reader.SetFileName(str(case_path.resolve()))
    reader.UpdateInformation()
    n_arrays = reader.GetNumberOfCellArrays()
    available = [reader.GetCellArrayName(i) for i in range(n_arrays)]
    reader.DisableAllCellArrays()
    enabled: list[str] = []
    for name in arrays:
        if name in available:
            reader.SetCellArrayStatus(name, 1)
            enabled.append(name)
    missing = [name for name in arrays if name not in enabled]
    if missing:
        raise ValueError(f"requested CFF cell arrays missing: {missing}; available={available}")
    reader.Update()
    multiblock = pv.wrap(reader.GetOutput())
    chosen_name, grid = _select_fluid_block(multiblock, zone_name)
    meta = {
        "reader": "vtkFLUENTCFFReader",
        "vtk_version": vtk.vtkVersion.GetVTKVersion(),
        "pyvista_version": pv.__version__,
        "available_cell_arrays": available,
        "enabled_cell_arrays": enabled,
        "zone_name": chosen_name,
        "n_cells": int(grid.n_cells),
        "n_points": int(grid.n_points),
        "bounds_m": [float(v) for v in grid.bounds],
    }
    return chosen_name, grid, meta


def run_cff_operators(
    *,
    case_path: Path,
    data_path: Path,
    out_run: Path,
    op_prefix: str,
    zone_name: str | None = None,
    plane_origin: list[float] | None = None,
    plane_normal: list[float] | None = None,
    line_a: list[float] | None = None,
    line_b: list[float] | None = None,
    n_points: int = 101,
    angle_limit_deg: float = 15.0,
) -> dict[str, Any]:
    """Run section velocity uniformity/angle and line-sample operators on any saved CFF case/data pair."""
    _validate_op_id(op_prefix)
    before_case = _file_record(case_path)
    before_data = _file_record(data_path)

    chosen_zone, grid, meta = load_cff_fluid_block(case_path, zone_name=zone_name)
    b = grid.bounds  # (xmin, xmax, ymin, ymax, zmin, zmax)
    center = [(b[0] + b[1]) / 2.0, (b[2] + b[3]) / 2.0, (b[4] + b[5]) / 2.0]

    origin = plane_origin if plane_origin is not None else center
    normal = plane_normal if plane_normal is not None else [0.0, 1.0, 0.0]

    sliced = grid.slice(normal=normal, origin=origin)
    if sliced.n_cells == 0:
        raise ValueError(f"slice at origin={origin}, normal={normal} produced 0 polygons")
    verts, conn = _extract_poly_connectivity(sliced)
    vel_xyz = np.column_stack(
        [np.asarray(sliced.cell_data[c], dtype=float) for c in VELOCITY_COMPONENTS]
    )
    sec_stats, per_face = section_velocity_metrics(
        verts,
        conn,
        vel_xyz,
        normal=normal,
        planarity_m=5e-5,
        angle_limit_deg=angle_limit_deg,
    )

    sec_op_id = _validate_op_id(f"{op_prefix}-section-velocity")
    sec_dir = out_run / "derived" / "ops" / sec_op_id
    sec_dir.mkdir(parents=True, exist_ok=False)
    sec_csv = sec_dir / "section_faces.csv"
    with sec_csv.open("x", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            ["face_index", "cx_m", "cy_m", "cz_m", "area_m2", "axial_m_s", "speed_m_s", "angle_deg"]
        )
        for i in range(len(per_face["areas_m2"])):
            c = per_face["centroids_m"][i]
            writer.writerow(
                [
                    i,
                    float(c[0]),
                    float(c[1]),
                    float(c[2]),
                    float(per_face["areas_m2"][i]),
                    float(per_face["axial_m_s"][i]),
                    float(per_face["speed_m_s"][i]),
                    float(per_face["angle_deg"][i]),
                ]
            )

    # Default line: span the sliced plane along its widest horizontal/in-plane extent through origin
    if line_a is None or line_b is None:
        sb = sliced.bounds
        e1, _, _ = _orthonormal_plane_basis(normal)
        half_span = max(sb[1] - sb[0], sb[3] - sb[2], sb[5] - sb[4]) * 0.55
        sc = [(sb[0] + sb[1]) / 2.0, (sb[2] + sb[3]) / 2.0, (sb[4] + sb[5]) / 2.0]
        pa = (np.asarray(sc) - half_span * e1).tolist()
        pb = (np.asarray(sc) + half_span * e1).tolist()
    else:
        pa, pb = line_a, line_b

    line_summary, line_rows = line_sample_dataset(
        grid,
        pa,
        pb,
        n_points,
        fields=("SV_P", "SV_U", "SV_V", "SV_W"),
        normal=normal,
    )
    line_op_id = _validate_op_id(f"{op_prefix}-line-sample")
    line_dir = out_run / "derived" / "ops" / line_op_id
    line_dir.mkdir(parents=True, exist_ok=False)
    line_csv = line_dir / "line_samples.csv"
    fieldnames = list(line_rows[0].keys())
    with line_csv.open("x", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(line_rows)

    after_case = _file_record(case_path)
    after_data = _file_record(data_path)
    inputs_unchanged = (
        before_case["sha256"] == after_case["sha256"]
        and before_data["sha256"] == after_data["sha256"]
        and before_case["mtime_ns"] == after_case["mtime_ns"]
        and before_data["mtime_ns"] == after_data["mtime_ns"]
    )
    if not inputs_unchanged:
        raise RuntimeError("source case/data changed during read-only operator execution")

    sec_payload = {
        "op_id": sec_op_id,
        "operator": "section-velocity-uniformity-and-angle",
        "generated_utc": _now_utc(),
        "renderer_or_reader": "host-vtk-cff",
        "reader_metadata": meta,
        "definitions": {
            "zone_name": chosen_zone,
            "location": "cell",
            "plane_origin_m": [float(v) for v in origin],
            "plane_normal": [float(v) for v in normal],
            "axial_formula": "u_n = u · n_hat",
            "angle_formula": "degrees(atan2(|u_t|, u_n))",
            "uniformity_formula": "1 - sum(|v_i - v_mean| * A_i) / (2 * |v_mean| * sum(A_i))",
        },
        "input_fingerprints": [before_case, before_data],
        "inputs_unchanged": inputs_unchanged,
        "face_table": sec_csv.relative_to(out_run).as_posix(),
        "metrics": sec_stats,
    }
    _save_json_exclusive(sec_dir / "result.json", sec_payload)

    line_payload = {
        "op_id": line_op_id,
        "operator": "line-sample-velocity-and-pressure",
        "generated_utc": _now_utc(),
        "renderer_or_reader": "host-vtk-cff",
        "reader_metadata": meta,
        "definitions": {
            "zone_name": chosen_zone,
            "out_of_domain_policy": "vtkValidPointMask==0 -> valid=False and null/NaN (never zero-filled)",
            "units": {"s_m": "m", "SV_P": "Pa", "SV_U": "m/s", "SV_V": "m/s", "SV_W": "m/s", "speed_m_s": "m/s", "axial_m_s": "m/s", "flow_angle_deg": "deg"},
        },
        "input_fingerprints": [before_case, before_data],
        "inputs_unchanged": inputs_unchanged,
        "sample_table": line_csv.relative_to(out_run).as_posix(),
        "summary": line_summary,
    }
    _save_json_exclusive(line_dir / "result.json", line_payload)

    return {
        "zone_name": chosen_zone,
        "section_result": str(sec_dir / "result.json"),
        "line_result": str(line_dir / "result.json"),
        "section_metrics": sec_stats,
        "line_summary": line_summary,
        "inputs_unchanged": inputs_unchanged,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--case", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out-run", type=Path, required=True)
    parser.add_argument("--op-prefix", required=True)
    parser.add_argument("--zone", default=None)
    parser.add_argument("--plane-origin", type=float, nargs=3, default=None)
    parser.add_argument("--plane-normal", type=float, nargs=3, default=None)
    parser.add_argument("--line-a", type=float, nargs=3, default=None)
    parser.add_argument("--line-b", type=float, nargs=3, default=None)
    parser.add_argument("--n-points", type=int, default=101)
    parser.add_argument("--angle-limit-deg", type=float, default=15.0)
    args = parser.parse_args()
    result = run_cff_operators(
        case_path=args.case.resolve(),
        data_path=args.data.resolve(),
        out_run=args.out_run.resolve(),
        op_prefix=args.op_prefix,
        zone_name=args.zone,
        plane_origin=args.plane_origin,
        plane_normal=args.plane_normal,
        line_a=args.line_a,
        line_b=args.line_b,
        n_points=args.n_points,
        angle_limit_deg=args.angle_limit_deg,
    )
    print(json.dumps(_json_safe(result), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Universal aerodynamic post-processing helpers (zero hardcoded geometry or case names).

Extracts raw wall pressure coefficient Cp(x/c) profiles from Fluent CFF `.cas.h5`/`.dat.h5`
using face centroids and adjacent boundary cell static pressure (`SV_P`).
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import h5py
import numpy as np

from .cff_pair import read_cell_field
from .connectivity import face_topology, zone_ranges


def extract_wall_cp_profile(
    case_path: str | Path,
    data_path: str | Path,
    wall_zones: list[str] | tuple[str, ...],
    *,
    p_inf_pa: float = 0.0,
    q_inf_pa: float,
    chord_axis: int = 0,
    normal_axis: int = 1,
    span_axis: int | None = None,
    span_target_m: float | None = None,
    span_tol_m: float | None = None,
    chord_bounds_m: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Extract sorted dimensionless chord Cp(x/c) along one or more wall zones.

    Uses adjacent cell-center `SV_P` (no approximate interpolation) and exact wall
    face centroids. For 3D wings, pass `span_axis`, `span_target_m`, and `span_tol_m`
    to isolate a spanwise station. Supply the physical leading and trailing coordinates
    for geometric x/c. Otherwise the coordinate spans only the sampled face centres.
    """
    if not wall_zones:
        raise ValueError("wall_zones must be non-empty")
    if not math.isfinite(p_inf_pa):
        raise ValueError("p_inf_pa must be finite")
    if not math.isfinite(q_inf_pa) or q_inf_pa <= 0.0:
        raise ValueError("q_inf_pa must be positive and finite")
    if not math.isfinite(p_inf_pa):
        raise ValueError("p_inf_pa must be finite")

    with h5py.File(case_path, "r") as hf:
        mesh = hf["meshes/1"]
        points, faces, _, owners, _ = face_topology(mesh)
        spans = zone_ranges(mesh)
    with h5py.File(data_path, "r") as hf:
        cells_grp = hf["results/1/phase-1/cells"]
        if "SV_P" not in cells_grp:
            raise ValueError("missing_SV_P_in_data")
        p_cell = read_cell_field(cells_grp["SV_P"])

    dim = points.shape[1]
    if chord_axis not in range(dim) or normal_axis not in range(dim) or chord_axis == normal_axis:
        raise ValueError(f"invalid chord_axis={chord_axis} / normal_axis={normal_axis} for dim={dim}")
    if span_axis is not None:
        if span_axis not in range(dim) or span_axis in (chord_axis, normal_axis):
            raise ValueError(f"invalid span_axis={span_axis} for dim={dim}")
        if (span_target_m is None or span_tol_m is None or not math.isfinite(span_target_m)
                or not math.isfinite(span_tol_m) or span_tol_m <= 0):
            raise ValueError("span_axis requires span_target_m and positive span_tol_m")

    coords_list = []
    cp_list = []
    zone_labels = []
    for zname in wall_zones:
        if zname not in spans:
            raise ValueError(f"missing_wall_zone:{zname}")
        sl, is_interior = spans[zname]
        if is_interior:
            raise ValueError(f"expected_external_wall_zone:{zname}")
        for idx in range(sl.start, sl.stop):
            ring = faces[idx]
            fc = points[ring].mean(axis=0)
            if span_axis is not None and abs(float(fc[span_axis]) - float(span_target_m)) > float(span_tol_m):
                continue
            c0 = int(owners[idx])
            if c0 < 0 or c0 >= len(p_cell):
                raise ValueError(f"missing_pressure_owner:{zname}:{idx}")
            p_val = float(p_cell[c0])
            if not math.isfinite(p_val):
                raise ValueError(f"non_finite_pressure_at_face:{zname}:{idx}")
            coords_list.append(fc)
            cp_list.append((p_val - float(p_inf_pa)) / float(q_inf_pa))
            zone_labels.append(zname)

    if not coords_list:
        raise ValueError("no_wall_faces_matched_cp_slice")

    coords = np.asarray(coords_list, dtype=float)
    cp_arr = np.asarray(cp_list, dtype=float)
    x_raw = coords[:, chord_axis]
    x_min, x_max = float(x_raw.min()), float(x_raw.max())
    if chord_bounds_m is not None:
        start, end = map(float, chord_bounds_m)
        if not math.isfinite(start) or not math.isfinite(end) or not start <= x_min <= x_max <= end:
            raise ValueError("chord_bounds_m do not enclose wall samples")
        x_min, x_max = start, end
    chord = x_max - x_min
    if chord <= 0.0 or not math.isfinite(chord):
        raise ValueError("degenerate_zero_chord_span")
    x_over_c = (x_raw - x_min) / chord
    y_norm = coords[:, normal_axis]

    order = np.argsort(x_over_c)
    return {
        "wall_zones": list(wall_zones),
        "sample_count": int(len(cp_arr)),
        "chord_m": chord,
        "coordinate_basis": "physical_chord" if chord_bounds_m is not None else "sample_extent",
        "x_min_m": x_min,
        "x_max_m": x_max,
        "cp_min": float(cp_arr.min()),
        "cp_max": float(cp_arr.max()),
        "x_over_c": [float(v) for v in x_over_c[order]],
        "normal_coord_m": [float(v) for v in y_norm[order]],
        "cp": [float(v) for v in cp_arr[order]],
        "zones": [zone_labels[int(i)] for i in order],
    }

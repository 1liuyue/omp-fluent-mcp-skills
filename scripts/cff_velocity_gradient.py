"""Native face-neighbour velocity gradient, vorticity and Q on the frozen stack CFF pair.

Offline only: the volume mesh is supplied by the caller (already carrying the
three independent cell columns SV_U / SV_V / SV_W).  Face adjacency comes from
the *source* CFF c0/c1 columns; no Fluent session, no solver truth, no BC ghost.
"""
from __future__ import annotations

from pathlib import Path

from probe_cff_pressure import load, save

# Mirrored from velocity_contract.  execute() always reads the frozen copy in
# run.json; these defaults exist so analytic_checks() is standalone.
DEFAULT_VELOCITY_CONTRACT = {
    "scope": {
        "zone_id": 68,
        "zone_name": "stack",
        "cell_id_first": 1,
        "cell_id_last": 1790755,
        "set_id": 1,
        "phase": "phase-1",
        "velocity_units": "m/s",
        "length_units": "m",
    },
    "gradient": {
        "origin_m": [0.0, 30.0, 0.0],
        "normal": [0.0, 1.0, 0.0],
        "stencil_condition_max": 1000.0,
        "tensor_atol_s_1": 5e-8,
        "curl_atol_s_1": 1e-7,
        "q_atol_s_2": 1e-7,
        "rtol": 2e-7,
        "geometry_atol_m": 5e-5,
        "analytic_atol": 1e-8,
    },
}

FACE_C0_PATH = "meshes/1/faces/c0/1"
FACE_C1_PATH = "meshes/1/faces/c1/1"
CELL_ARRAY = "__gradient_source_cell__"


# --------------------------------------------------------------------------- #
# Numerical core (pure, independently testable)
# --------------------------------------------------------------------------- #
def fit_tensor(offsets, differences, condition_max: float) -> dict:
    """Weighted (1/r^2) native face-neighbour LS tensor plus an independent SVD tensor.

    ``G[i, j] = d(u_i)/d(x_j)``: rows are velocity components, columns are the
    three spatial directions.  A rank-3 design matrix and a condition number at
    or below the frozen cap are mandatory; rejected stencils never yield zeros.
    """
    import numpy as np

    d = np.asarray(offsets, dtype=float)
    dv = np.asarray(differences, dtype=float)
    result = {"n": int(d.shape[0]) if d.ndim == 2 else 0, "condition": None,
              "rank": 0, "G_lstsq": None, "G_svd": None, "reason": None}
    if d.ndim != 2 or d.shape[1] != 3 or dv.shape != d.shape or d.shape[0] < 3:
        result["reason"] = "insufficient_neighbors"
        return result
    r = np.linalg.norm(d, axis=1)
    if not np.isfinite(r).all() or (r <= 0).any() or not np.isfinite(dv).all():
        result["reason"] = "non_finite_or_duplicate_center"
        return result
    sqrt_w = 1.0 / r
    A = d * sqrt_w[:, None]
    B = dv * sqrt_w[:, None]
    try:
        G_lstsq, _, rank, singular = np.linalg.lstsq(A, B, rcond=None)
    except np.linalg.LinAlgError:
        result["reason"] = "lstsq_failed"
        return result
    result["rank"] = int(rank)
    if rank < 3:
        result["reason"] = "rank_deficient"
        return result
    condition = float(singular[0] / singular[-1])
    result["condition"] = condition
    if not np.isfinite(condition) or condition > condition_max:
        result["reason"] = "ill_conditioned"
        return result
    try:
        U, S, Vt = np.linalg.svd(A, full_matrices=False)
        # V diag(1/S) U^T B -- independent of the lstsq code path above.
        G_svd = (Vt.T / S) @ (U.T @ B)
    except np.linalg.LinAlgError:
        result["reason"] = "svd_failed"
        return result
    # lstsq/SVD solve A @ X = B, i.e. X[k, j] = du_j/dx_k (direction rows).
    # Transpose to the declared convention G[i, j] = du_i/dx_j (component rows).
    result["G_lstsq"] = G_lstsq.T
    result["G_svd"] = G_svd.T
    return result


def curl_from_tensor(G):
    """Vorticity (curl u) for G[i,j] = d(u_i)/d(x_j), units 1/s."""
    import numpy as np

    G = np.asarray(G, dtype=float)
    return np.array([G[2, 1] - G[1, 2], G[0, 2] - G[2, 0], G[1, 0] - G[0, 1]])


def q_from_tensor(G) -> float:
    """Q criterion via the compressible-safe identity Q = -tr(G@G)/2 (1/s^2)."""
    import numpy as np

    G = np.asarray(G, dtype=float)
    return -0.5 * float(np.sum(G * G.T))


def _within(a, b, atol: float, rtol: float) -> bool:
    import numpy as np

    return bool(np.all(np.abs(np.asarray(a) - np.asarray(b)) <= atol + rtol * np.abs(np.asarray(b))))


def _json_number(value):
    import math

    return float(value) if value is not None and math.isfinite(float(value)) else None


# --------------------------------------------------------------------------- #
# Analytic capability proof -- runs on a synthetic structured hex grid
# --------------------------------------------------------------------------- #
def analytic_checks() -> dict:
    import numpy as np
    import pyvista as pv

    frozen = DEFAULT_VELOCITY_CONTRACT["gradient"]
    atol = frozen["analytic_atol"]
    cap = frozen["stencil_condition_max"]
    tensor_atol = frozen["tensor_atol_s_1"]
    curl_atol = frozen["curl_atol_s_1"]
    q_atol = frozen["q_atol_s_2"]
    rtol = frozen["rtol"]

    nx = ny = nz = 4
    grid = pv.ImageData(dimensions=(nx + 1, ny + 1, nz + 1), spacing=(1, 1, 1)).cast_to_unstructured_grid()
    centres = grid.cell_centers().points.astype(float)

    def index(ix, iy, iz):
        return (iz * ny + iy) * nx + ix

    def stencil(ix, iy, iz):
        out = []
        limits = (nx, ny, nz)
        base = (ix, iy, iz)
        for axis in range(3):
            for sign in (-1, 1):
                c = list(base)
                c[axis] += sign
                if 0 <= c[axis] < limits[axis]:
                    out.append(index(*c))
        return sorted(set(out))

    omega = 2.0  # rigid rotation about +z with angular speed 2 rad/s
    fields = {
        "rigid_rotation": (
            lambda r: np.array([-omega * r[1], omega * r[0], 0.0]),
            np.array([[0.0, -omega, 0.0], [omega, 0.0, 0.0], [0.0, 0.0, 0.0]]),
            np.array([0.0, 0.0, 2.0 * omega]), 2.0 * omega,
        ),
        "pure_strain": (
            lambda r: np.array([r[0], -r[1], 0.0]),
            np.diag([1.0, -1.0, 0.0]),
            np.zeros(3), -1.0,
        ),
        "uniform_flow": (
            lambda r: np.array([1.0, 2.0, 3.0]),
            np.zeros((3, 3)), np.zeros(3), 0.0,
        ),
    }
    cases = {}
    worst = {"tensor": 0.0, "curl": 0.0, "q": 0.0, "svd": 0.0}
    for name, (velocity, analytic_G, analytic_curl, analytic_q) in fields.items():
        values = np.array([velocity(c) for c in centres])
        max_tensor = max_curl = max_q = 0.0
        accepted = 0
        for iz in range(1, nz - 1):
            for iy in range(1, ny - 1):
                for ix in range(1, nx - 1):
                    i = index(ix, iy, iz)
                    ns = stencil(ix, iy, iz)
                    fit = fit_tensor(centres[ns] - centres[i], values[ns] - values[i], cap)
                    if fit["G_lstsq"] is None:
                        continue
                    accepted += 1
                    G = fit["G_lstsq"]
                    max_tensor = max(max_tensor, float(np.abs(G - analytic_G).max()))
                    max_curl = max(max_curl, float(np.abs(curl_from_tensor(G) - analytic_curl).max()))
                    max_q = max(max_q, abs(q_from_tensor(G) - analytic_q))
                    worst["svd"] = max(worst["svd"], float(np.abs(fit["G_lstsq"] - fit["G_svd"]).max()))
        worst["tensor"] = max(worst["tensor"], max_tensor)
        worst["curl"] = max(worst["curl"], max_curl)
        worst["q"] = max(worst["q"], max_q)
        cases[name] = {
            "cells": accepted,
            "analytics": {"G": analytic_G.tolist(), "curl_s_1": analytic_curl.tolist(), "Q_s_2": analytic_q},
            "max_tensor_error_s_1": max_tensor,
            "max_curl_error_s_1": max_curl,
            "max_q_error_s_2": max_q,
            "ok": accepted > 0 and max_tensor <= atol and max_curl <= atol and max_q <= atol,
        }

    # A boundary cell sees a one-sided stencil; the tensor is still exact for a
    # linear field but the boundary is explicitly NOT released for real data.
    bi, bj, bk = 0, 1, 1
    b = index(bi, bj, bk)
    bn = stencil(bi, bj, bk)
    bvalues = np.array([fields["rigid_rotation"][0](c) for c in centres])
    bfit = fit_tensor(centres[bn] - centres[b], bvalues[bn] - bvalues[b], cap)
    one_sided = {
        "stencil_size": len(bn), "one_sided_axis": "x", "released": False,
        "max_tensor_error_s_1": (float(np.abs(bfit["G_lstsq"] - fields["rigid_rotation"][1]).max())
                                 if bfit["G_lstsq"] is not None else None),
        "reason_if_unreleased": "no BC ghost in the saved case; boundary-touching cells are excluded",
    }
    one_sided["ok"] = one_sided["max_tensor_error_s_1"] is not None and one_sided["max_tensor_error_s_1"] <= atol

    # Rejection paths: collinear stencil and an over-conditioned stencil must
    # not manufacture zeros.
    collinear = fit_tensor(np.array([[1.0, 0, 0], [2.0, 0, 0], [3.0, 0, 0]]),
                           np.zeros((3, 3)), cap)
    # Nearly parallel offsets survive 1/r weighting but make the weighted
    # design matrix ill-conditioned; the frozen cap must reject them.
    ill = fit_tensor(np.array([[1.0, 0, 0], [1.0, 1e-4, 0], [1.0, 0, 1e-4]]),
                     np.zeros((3, 3)), cap)
    rejections = {
        "collinear": collinear["reason"], "ill_conditioned": ill["reason"],
        "collinear_no_tensor": collinear["G_lstsq"] is None,
        "ill_no_tensor": ill["G_lstsq"] is None,
    }
    rejections["ok"] = (rejections["collinear"] == "rank_deficient"
                        and rejections["ill_conditioned"] == "ill_conditioned"
                        and rejections["collinear_no_tensor"] and rejections["ill_no_tensor"])

    svd_ok = _within(np.zeros(9), np.full(9, worst["svd"]), tensor_atol, rtol)
    curl_ok = worst["curl"] <= min(atol, curl_atol)
    q_ok = worst["q"] <= min(atol, q_atol)
    cases_ok = all(case["ok"] for case in cases.values())
    rotation_Q = cases["rigid_rotation"]["analytics"]["Q_s_2"]
    strain_Q = cases["pure_strain"]["analytics"]["Q_s_2"]
    uniform_Q = cases["uniform_flow"]["analytics"]["Q_s_2"]
    verdict_ok = bool(cases_ok and svd_ok and one_sided["ok"] and rejections["ok"]
                      and rotation_Q > 0 > strain_Q and uniform_Q == 0.0)
    return {
        "qualified": verdict_ok,
        "vorticity_qualified": bool(verdict_ok and curl_ok),
        "q_qualified": bool(verdict_ok and q_ok),
        "grid": "4x4x4 unit hexes, VTK parametric cell centres, m",
        "omega_rad_s": omega,
        "tolerances": {"analytic": atol, "tensor": tensor_atol, "curl": curl_atol,
                       "q": q_atol, "rtol": rtol, "condition_max": cap},
        "cases": cases,
        "cross_validation": {"method": "lstsq vs explicit SVD pseudo-inverse on the identical weighted stencil",
                             "max_tensor_difference_s_1": worst["svd"], "ok": svd_ok},
        "one_sided_boundary": one_sided,
        "rejections": rejections,
        "q_identity": "Q = -tr(G@G)/2 = 0.5(||W||^2-||S||^2); compressible-safe, not -||G||_F^2/2",
        "max_errors": {"tensor_s_1": worst["tensor"], "curl_s_1": worst["curl"], "q_s_2": worst["q"]},
        "note": "synthetic capability proof only; not solver truth and not a wall-gradient claim",
    }


# --------------------------------------------------------------------------- #
# CFF face adjacency
# --------------------------------------------------------------------------- #
def cff_adjacency(case: str, target_ids, scope: dict) -> dict:
    """Read c0/c1 once, returning one-ring neighbours and boundary membership."""
    import h5py
    import numpy as np

    first, last = int(scope["cell_id_first"]), int(scope["cell_id_last"])
    with h5py.File(case, "r") as handle:
        c0 = handle[FACE_C0_PATH]
        c1 = handle[FACE_C1_PATH]
        c0_min, c0_max = int(c0.attrs["minId"][0]), int(c0.attrs["maxId"][0])
        c1_min, c1_max = int(c1.attrs["minId"][0]), int(c1.attrs["maxId"][0])
        if c0_min != 1 or c1_max != c0_max or c1.shape[0] != c1_max - c1_min + 1:
            raise ValueError("unexpected CFF c0/c1 face-ID offset")
        # c1 covers interior face IDs c1_min..c1_max; c0 is indexed by face ID.
        c0_interior = c0[c1_min - 1:c1_max]
        c1_interior = c1[:]
        boundary_c0 = c0[:c1_min - 1]
    if (c0_interior.shape[0] != c1_interior.shape[0]
            or not (first <= int(min(c0_interior.min(), c1_interior.min()))
                    and int(max(c0_interior.max(), c1_interior.max())) <= last)):
        raise ValueError("CFF face cell IDs outside the frozen volume zone")

    is_target = np.zeros(last + 1, dtype=bool)
    is_target[np.asarray(target_ids, dtype=np.int64)] = True
    selected = is_target[c0_interior] | is_target[c1_interior]
    a = c0_interior[selected].astype(np.int64)
    b = c1_interior[selected].astype(np.int64)
    neighbours: dict[int, list[int]] = {}
    for left, right in zip(a, b, strict=True):
        if is_target[left]:
            neighbours.setdefault(int(left), []).append(int(right))
        if is_target[right] and right != left:
            neighbours.setdefault(int(right), []).append(int(left))

    boundary_ids = boundary_c0.astype(np.int64)
    is_boundary = np.zeros(last + 1, dtype=bool)
    is_boundary[boundary_ids] = True
    return {
        "neighbours": neighbours,
        "is_boundary": is_boundary,
        "interior_face_id_range": [c1_min, c1_max],
        "boundary_face_id_range": [c0_min, c1_min - 1],
        "boundary_cell_count": int(np.count_nonzero(is_boundary)),
        "interior_face_samples": int(selected.sum()),
        "cell_id_range": [first, last],
    }


# --------------------------------------------------------------------------- #
# Slice + field packaging
# --------------------------------------------------------------------------- #
def slice_source_cells(mesh, gradient_contract: dict):
    """Slice the volume and return (cut, 0-based source VTK cell IDs per polygon)."""
    import numpy as np

    added = CELL_ARRAY not in mesh.cell_data
    if added:
        mesh.cell_data[CELL_ARRAY] = np.arange(mesh.n_cells, dtype=np.int64)
    try:
        cut = mesh.slice(normal=gradient_contract["normal"],
                         origin=gradient_contract["origin_m"], generate_triangles=False)
    finally:
        if added:
            del mesh.cell_data[CELL_ARRAY]
    ids = cut.cell_data.get(CELL_ARRAY)
    if ids is None:
        raise RuntimeError("VTK cut did not carry the injected source cell ID")
    return cut, np.asarray(ids, dtype=np.int64)


def max_plane_residual(points, origin, normal) -> float:
    import numpy as np

    unit = np.asarray(normal, dtype=float)
    return float(abs((np.asarray(points) - origin) @ (unit / np.linalg.norm(unit))).max()) if len(points) else 0.0


def write_field_npz(path: Path, cut, values) -> None:
    """Omit non-finite polygons; write vertices + VTK flattened polygon connectivity."""
    import numpy as np

    faces = np.asarray(cut.faces, dtype=np.int64).ravel()
    points = np.asarray(cut.points, dtype=float)
    out_faces: list[int] = []
    new_points: list = []
    remap: dict[int, int] = {}
    out_values: list[float] = []
    position = 0
    for value in values:
        count = int(faces[position])
        position += 1
        polygon = faces[position:position + count]
        position += count
        if not np.isfinite(value):
            continue
        fresh = []
        for old in polygon:
            old = int(old)
            if old not in remap:
                remap[old] = len(new_points)
                new_points.append(points[old])
            fresh.append(remap[old])
        out_faces.extend((len(fresh), *fresh))
        out_values.append(float(value))
    if position != faces.size:
        raise ValueError("cut scalar count does not match polygon connectivity")
    np.savez_compressed(path,
                        vertices=np.asarray(new_points, dtype=float).reshape(-1, 3),
                        connectivity=np.asarray(out_faces, dtype=np.int64).ravel(),
                        values=np.asarray(out_values, dtype=float))


def scene_record(*, name, surface, field, units, bar_title, view, time_or_set,
                 values, display=None) -> dict:
    """Build one contour scene entry with its own range (no clipping)."""
    finite = [float(v) for v in values if float(v) == float(v) and abs(float(v)) != float("inf")]
    low, high = (min(finite), max(finite)) if finite else (None, None)
    scene = {
        "name": name, "kind": "contour", "field": field, "units": units,
        "surfaces": [surface], "view": view, "time_or_set": str(time_or_set),
        "title": f"Stack | y = 30 m | {field}", "bar_title": bar_title,
        "size": [1150, 950],
        "distribution": {"endpoint_fraction": 0.02, "near_endpoint_warn_fraction": 0.25},
    }
    shown = [low, high]
    if display and display.get("symmetric") and finite:
        limit = max(abs(low), abs(high))
        shown = [-limit, limit]
        scene["cmap"] = "coolwarm"
    if display:
        scene["display"] = display
    return {
        "scene": scene, "range": shown, "range_source": "symmetric-data" if shown != [low, high] else "data",
        "surfaces": [{"surface": surface, "npz": f"{field}.npz", "field": field,
                      "association": "cell", "value_count": len(finite), "finite": len(finite),
                      "min": low, "max": high}],
    }


# --------------------------------------------------------------------------- #
# Real execution
# --------------------------------------------------------------------------- #
def execute(run: Path, mesh) -> None:
    import numpy as np

    contract = load(run / "run.json")
    frozen = contract["velocity_contract"]
    scope, grad = frozen["scope"], frozen["gradient"]
    first, last = int(scope["cell_id_first"]), int(scope["cell_id_last"])
    required = ("SV_U", "SV_V", "SV_W")
    if mesh.n_cells != last - first + 1 or any(name not in mesh.cell_data for name in required):
        raise ValueError("volume mesh does not match the frozen velocity cell scope")
    if len({len(mesh.cell_data[name]) for name in required}) != 1:
        raise ValueError("velocity cell arrays are not aligned")

    analytic = analytic_checks()
    if not analytic["qualified"]:
        raise RuntimeError("analytic velocity-gradient capability is not qualified")

    cut, vtk_source = slice_source_cells(mesh, grad)
    target_ids = vtk_source + first
    if not target_ids.size or np.any((target_ids < first) | (target_ids > last)):
        raise ValueError("the cut must preserve at least one valid native volume cell ID")
    unique_ids, inverse = np.unique(target_ids, return_inverse=True)
    duplicate_ids = unique_ids[np.bincount(inverse) > 1]
    plane_error = max_plane_residual(cut.points, grad["origin_m"], grad["normal"])
    geometry_ok = bool(plane_error <= grad["geometry_atol_m"])

    adjacency = cff_adjacency(next(row["path"] for row in contract["inputs"] if row["role"] == "case"),
                              unique_ids, scope)
    is_boundary = adjacency["is_boundary"]
    centres = mesh.cell_centers().points.astype(float)  # VTK vtkCellCenters parametric centre, m
    velocity = np.column_stack([np.asarray(mesh.cell_data[name], dtype=float) for name in required])

    source_rows: list[dict] = []
    vort_full = np.full(cut.n_cells, np.nan, dtype=float)
    q_full = np.full(cut.n_cells, np.nan, dtype=float)
    reason_counts = {key: 0 for key in ("boundary_touching", "neighbor_out_of_bounds",
                                        "insufficient_neighbors", "rank_deficient",
                                        "ill_conditioned", "crosscheck_failed", "non_finite")}
    worst_cross = {"tensor": 0.0, "curl": 0.0, "q": 0.0}
    accepted = 0
    curl_fail = q_fail = 0
    for cell_id in unique_ids:
        cid = int(cell_id)
        reason = None
        masks = {"boundary_touching": False, "neighbor_out_of_bounds": 0,
                 "boundary_neighbors_removed": 0, "duplicate_neighbors_removed": 0}
        row = {"cell_id": cid, "center_m": [float(v) for v in centres[cid - first]],
               "G": None, "wx": None, "wy": None, "wz": None, "Q": None,
               "curl_magnitude": None, "condition": None, "rank": 0,
               "stencil_ids": [], "masks": masks, "status": None}
        raw = adjacency["neighbours"].get(cid, [])
        out_of_range = [n for n in raw if n < first or n > last]
        masks["neighbor_out_of_bounds"] = len(out_of_range)
        valid = [n for n in raw if first <= n <= last]
        valid = sorted(set(valid))
        masks["duplicate_neighbors_removed"] = len(raw) - len(out_of_range) - len(valid)
        stencil = [n for n in valid if not is_boundary[n]]
        masks["boundary_neighbors_removed"] = len(valid) - len(stencil)
        row["stencil_ids"] = stencil
        if bool(is_boundary[cid]):
            masks["boundary_touching"] = True
            reason = "boundary_touching"
        elif out_of_range:
            reason = "neighbor_out_of_bounds"
        elif len(stencil) < 3:
            reason = "insufficient_neighbors"
        if reason is None:
            offsets = centres[np.asarray(stencil) - first] - centres[cid - first]
            differences = velocity[np.asarray(stencil) - first] - velocity[cid - first]
            fit = fit_tensor(offsets, differences, grad["stencil_condition_max"])
            row["rank"] = fit["rank"]
            row["condition"] = _json_number(fit["condition"])
            if fit["G_lstsq"] is None:
                reason = fit["reason"]
            else:
                G, ref_G = fit["G_lstsq"], fit["G_svd"]
                curl, q = curl_from_tensor(G), q_from_tensor(G)
                rotation = (ref_G - ref_G.T) / 2
                strain = (ref_G + ref_G.T) / 2
                ref_curl = 2 * rotation[[2, 0, 1], [1, 2, 0]]
                ref_q = float((np.square(rotation).sum() - np.square(strain).sum()) / 2)
                worst_cross["tensor"] = max(worst_cross["tensor"], float(np.abs(G - ref_G).max()))
                worst_cross["curl"] = max(worst_cross["curl"], float(np.abs(curl - ref_curl).max()))
                worst_cross["q"] = max(worst_cross["q"], abs(q - ref_q))
                delta_ok = _within(G, ref_G, grad["tensor_atol_s_1"], grad["rtol"])
                if not delta_ok:
                    reason = "crosscheck_failed"
                elif not np.isfinite(curl).all() or not np.isfinite(q):
                    reason = "non_finite"
                else:
                    row["G"] = [[float(v) for v in line] for line in G]
                    row["wx"], row["wy"], row["wz"] = [float(v) for v in curl]
                    row["curl_magnitude"] = float(np.linalg.norm(curl))
                    row["Q"] = q
                    curl_ok = _within(curl, ref_curl, grad["curl_atol_s_1"], grad["rtol"])
                    q_ok = _within(q, ref_q, grad["q_atol_s_2"], grad["rtol"])
                    row["curl_crosscheck_ok"], row["q_crosscheck_ok"] = curl_ok, q_ok
                    curl_fail += not curl_ok
                    q_fail += not q_ok
                    row["status"] = "accepted"
                    accepted += 1
                    polygon_rows = np.flatnonzero(target_ids == cid)
                    if curl_ok:
                        vort_full[polygon_rows] = row["curl_magnitude"]
                    if q_ok:
                        q_full[polygon_rows] = q
        if reason is not None:
            row["status"] = reason
            reason_counts[reason] = reason_counts.get(reason, 0) + 1
        source_rows.append(row)

    tensor_ok = reason_counts["crosscheck_failed"] == 0 and reason_counts["non_finite"] == 0
    scoped = bool(geometry_ok and accepted > 0 and tensor_ok)
    vorticity_qualified = bool(scoped and curl_fail == 0 and analytic["vorticity_qualified"])
    q_qualified = bool(scoped and q_fail == 0 and analytic["q_qualified"])
    qualified = vorticity_qualified and q_qualified

    finite_vort = vort_full[np.isfinite(vort_full)]
    finite_q = q_full[np.isfinite(q_full)]
    adjacency_report = {key: value for key, value in adjacency.items()
                        if key not in ("neighbours", "is_boundary")}
    adjacency_report.update({"source": f"case HDF5 {FACE_C0_PATH} / {FACE_C1_PATH}",
                             "boundary_source": "c0 of face IDs absent from c1; wall/outlet/inlet zone IDs "
                                                "from the original case zoneTopology"})
    results = {
        "qualified": qualified,
        "vorticity_qualified": vorticity_qualified,
        "q_qualified": q_qualified,
        "route": "host-vtk-cff volume + source-CFF face-neighbour weighted least squares",
        "contract": frozen,
        "units": {"length": "m", "velocity": "m/s", "gradient": "1/s",
                  "vorticity": "1/s", "Q": "1/s^2"},
        "cell_center_convention": "VTK vtkCellCenters parametric cell centre in stored CFF mesh coordinates (m); "
                                  "centres are volume cells only, never slice nodes or cut polygons",
        "cross_validation": "np.linalg.lstsq vs an independent explicit SVD pseudo-inverse on the identical "
                            "weighted stencil; agreement checks the arithmetic, not a solver truth",
        "q_identity": "Q = -tr(G@G)/2 = 0.5(||W||^2-||S||^2); signed, compressible-safe",
        "adjacency": adjacency_report,
        "slice": {"origin_m": grad["origin_m"], "normal": grad["normal"],
                  "polygons": int(cut.n_cells), "unique_source_cells": int(unique_ids.size),
                  "duplicate_cut_cell_count": int(duplicate_ids.size),
                  "duplicate_cut_cell_ids": [int(v) for v in duplicate_ids],
                  "max_plane_residual_m": plane_error, "geometry_atol_m": grad["geometry_atol_m"],
                  "geometry_ok": geometry_ok,
                  "field_association": "one value per source volume cell copied to each cut polygon"},
        "selection": {"target_cells": int(unique_ids.size), "accepted_stencils": accepted,
                      "exclusions": reason_counts,
                      "boundary_gradient_released": False,
                      "note": "real saved case has no BC ghost; all edge-touching cells are excluded and reported. "
                              "These are interior cell gradients, NOT wall gradients."},
        "fields": {
            "vorticity_magnitude": {"units": "1/s", "count": int(finite_vort.size),
                                    "min": _json_number(finite_vort.min()) if finite_vort.size else None,
                                    "max": _json_number(finite_vort.max()) if finite_vort.size else None},
            "Q": {"units": "1/s^2", "count": int(finite_q.size),
                  "min": _json_number(finite_q.min()) if finite_q.size else None,
                  "max": _json_number(finite_q.max()) if finite_q.size else None},
        },
        "cross_check": {"max_tensor_difference_s_1": worst_cross["tensor"],
                        "max_curl_component_difference_s_1": worst_cross["curl"],
                        "max_q_difference_s_2": worst_cross["q"],
                        "curl_out_of_tolerance_cells": curl_fail, "q_out_of_tolerance_cells": q_fail,
                        "independent_curl_q": "antisymmetric tensor curl and Frobenius norm difference of SVD-fit rotation and strain",
                        "tolerances": {k: grad[k] for k in ("tensor_atol_s_1", "curl_atol_s_1",
                                                            "q_atol_s_2", "rtol")},
                        "tensor_ok": tensor_ok},
        "analytic": analytic,
        "source_table": source_rows,
        "uncovered": ["other CFF pairs or versions", "transients and other phases",
                      "wall/boundary gradients (no BC ghost in saved data)",
                      "solver-reported gradient truth"],
    }
    save(run / "derived/gradient-results.json", results)

    if accepted == 0:
        return
    base = run / "extract-gradient"
    base.mkdir(exist_ok=True)
    vort_name, q_name = "vorticity_magnitude", "Q"
    write_field_npz(base / f"{vort_name}.npz", cut, vort_full)
    write_field_npz(base / f"{q_name}.npz", cut, q_full)
    vort_entry = scene_record(name="stack-vorticity-y30", surface="stack:y30-vorticity",
                              field=vort_name, units="1/s",
                              bar_title="Vorticity magnitude |curl u| [1/s]",
                              view="xz", time_or_set=scope["set_id"],
                              values=vort_full)
    q_entry = scene_record(name="stack-q-y30", surface="stack:y30-Q", field=q_name,
                           units="1/s^2", bar_title="Q criterion [1/s^2] (signed)",
                           view="xz", time_or_set=scope["set_id"], values=q_full,
                           display={"symmetric": True, "q_sign": True,
                                    "note": "signed symmetric colour scale; full data range, no clipping to hide warnings"})
    inputs = {row["role"]: row for row in contract["inputs"]}
    manifest = {"schema_version": 1, "stage": "extract-gradient",
                "route": "host-vtk-cff + native-face-neighbour LS",
                "case": inputs["case"], "data": inputs["data"],
                "scenes": [vort_entry, q_entry]}
    save(base / "manifest.json", manifest)

    vtp = cut.copy()
    vtp.cell_data[vort_name + "_1_over_s"] = vort_full
    vtp.cell_data["Q_1_over_s2"] = q_full
    vtp.cell_data["source_cell_id_cff"] = target_ids
    vtp.save(run / "derived/stack-gradient-y30.vtp")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    args = parser.parse_args()
    # A standalone call needs the mesh supplied by the orchestrator; analytic
    # checks are the only fully self-contained entry point.
    print(__doc__)

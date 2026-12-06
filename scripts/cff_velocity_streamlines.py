"""Offline, bounded CFF velocity streamlines with explicit cell-to-point evidence.

The worker never launches Fluent. It consumes one already-read VTK volume block
with independent cell arrays SV_U/SV_V/SV_W, converts them to nodal vectors by
an explicit equal-incident-cell arithmetic mean, and traces steady streamlines
with VTK's adaptive RK45 integrator. All claims are scoped to the frozen run
contract; the polylines are steady integral curves, not transient pathlines.
"""
from __future__ import annotations

from pathlib import Path
from time import perf_counter

import numpy as np

from probe_cff_pressure import load, save

COMPONENTS = ("SV_U", "SV_V", "SV_W")
VECTOR_NAME = "SV_VELOCITY"
NODE_CHECK_COUNT = 16
VTK_RK45_ENUM_VALUE = 2  # vtkStreamTracer.RUNGE_KUTTA45; frozen contract says 45.
GEOMETRIC_CAP = 100  # host post-processing terminator, not a vtkStreamTracer code
REASON_NAMES = {
    1: "OUT_OF_DOMAIN",
    2: "NOT_INITIALIZED",
    3: "UNEXPECTED_VALUE",
    4: "OUT_OF_LENGTH",
    5: "OUT_OF_STEPS",
    6: "STAGNATION",
    GEOMETRIC_CAP: "GEOMETRIC_LENGTH_CAP",
}
ACCEPTABLE_TERMINATIONS = {"OUT_OF_LENGTH", "OUT_OF_DOMAIN", "OUT_OF_STEPS", "GEOMETRIC_LENGTH_CAP"}
FROZEN_SEEDS = (
    (0.0, 30.0, 0.0),
    (1.5, 30.0, 0.0),
    (-1.5, 30.0, 0.0),
    (0.0, 30.0, 1.5),
    (0.0, 30.0, -1.5),
)
ANALYTIC_SHAPE = (
    "dict with qualified, shape, tolerance, cell_to_point, forward, backward, outside"
)


def velocity_contract(run: Path) -> dict:
    """Parse and freeze-check the velocity scope/integration fields in run.json."""
    document = load(Path(run) / "run.json")
    raw = document.get("velocity_contract")
    if not isinstance(raw, dict):
        raise ValueError("run.json has no velocity_contract object")
    scope = raw.get("scope")
    stream = raw.get("streamline")
    if not isinstance(scope, dict) or not isinstance(stream, dict):
        raise ValueError("velocity_contract needs scope and streamline objects")

    scope_keys = (
        "zone_id", "zone_name", "cell_id_first", "cell_id_last", "set_id",
        "phase", "velocity_units", "length_units",
    )
    stream_keys = (
        "seeds_m", "direction", "integrator_type", "max_length_m",
        "initial_step_m", "min_step_m", "max_step_m", "max_steps",
        "max_error", "terminal_speed_m_s", "seed_atol_m", "min_tangent_cos",
        "node_atol_m_s", "node_rtol",
    )
    missing = [key for key in scope_keys if key not in scope] + [
        key for key in stream_keys if key not in stream
    ]
    if missing:
        raise ValueError(f"velocity_contract is missing frozen fields: {missing}")

    expected_scope = {
        "zone_id": 68,
        "zone_name": "stack",
        "cell_id_first": 1,
        "cell_id_last": 1790755,
        "set_id": 1,
        "phase": "phase-1",
        "velocity_units": "m/s",
        "length_units": "m",
    }
    for key, value in expected_scope.items():
        if scope[key] != value:
            raise ValueError(f"frozen scope.{key} is {scope[key]!r}, expected {value!r}")

    if stream["direction"] != "forward":
        raise ValueError("only the frozen forward streamline direction is released")
    if int(stream["integrator_type"]) != 45:
        raise ValueError("frozen integrator_type must identify RK45 as 45")

    seeds = np.asarray(stream["seeds_m"], dtype=float)
    if seeds.shape != (5, 3) or not np.isfinite(seeds).all():
        raise ValueError("five finite xyz seeds are required")
    if not np.allclose(seeds, np.asarray(FROZEN_SEEDS), rtol=0.0, atol=1e-9):
        raise ValueError("streamline seeds differ from the frozen y = 30 m set")

    max_length = float(stream["max_length_m"])
    initial = float(stream["initial_step_m"])
    minimum = float(stream["min_step_m"])
    maximum = float(stream["max_step_m"])
    max_steps = int(stream["max_steps"])
    max_error = float(stream["max_error"])
    terminal = float(stream["terminal_speed_m_s"])
    seed_atol = float(stream["seed_atol_m"])
    min_cos = float(stream["min_tangent_cos"])
    node_atol = float(stream["node_atol_m_s"])
    node_rtol = float(stream["node_rtol"])
    if not (0.0 < minimum <= initial <= maximum):
        raise ValueError("step sizes must satisfy 0 < min <= initial <= max")
    if max_length <= 0 or max_steps <= 0 or max_error <= 0 or terminal < 0:
        raise ValueError("positive length, steps, error and non-negative terminal speed required")
    if seed_atol <= 0 or not (0.0 < min_cos <= 1.0) or node_atol < 0 or node_rtol < 0:
        raise ValueError("invalid seed, tangent or node-check tolerances")

    return {
        "raw": raw,
        "scope": dict(scope),
        "stream": dict(stream),
        "seeds_m": seeds.tolist(),
        "expected_cell_count": int(scope["cell_id_last"]) - int(scope["cell_id_first"]) + 1,
        "node_check_count": NODE_CHECK_COUNT,
    }


def _as_vtk(mesh):
    if hasattr(mesh, "GetNumberOfCells") and hasattr(mesh, "GetCellData"):
        return mesh
    if hasattr(mesh, "unwrap"):
        return mesh.unwrap()
    raise TypeError("mesh must be a VTK volume grid or a PyVista wrapper")


def _array(attributes, name):
    array = attributes.GetArray(name) if attributes is not None else None
    if array is None:
        return None
    from vtkmodules.util.numpy_support import vtk_to_numpy

    return vtk_to_numpy(array)



def _point_coordinates(output) -> np.ndarray:
    from vtkmodules.util.numpy_support import vtk_to_numpy

    if output.GetPoints() is None:
        return np.empty((0, 3), dtype=float)
    return np.asarray(vtk_to_numpy(output.GetPoints().GetData()), dtype=float).reshape(-1, 3)

def _cell_xyz(vtk_mesh) -> np.ndarray:
    n_cells = int(vtk_mesh.GetNumberOfCells())
    if n_cells <= 0:
        raise ValueError("empty volume grid")
    cell_data = vtk_mesh.GetCellData()
    xyz = np.empty((n_cells, 3), dtype=np.float64)
    for component, name in enumerate(COMPONENTS):
        array = cell_data.GetArray(name)
        if array is None:
            raise ValueError(f"missing cell velocity array {name}")
        if array.GetNumberOfComponents() != 1 or array.GetNumberOfTuples() != n_cells:
            raise ValueError(f"{name} must have one finite scalar per volume cell")
        xyz[:, component] = _array(cell_data, name)
    if not np.isfinite(xyz).all():
        raise ValueError("SV_U/SV_V/SV_W contain non-finite cell values")
    return xyz


def _convert_to_nodes(vtk_mesh, xyz: np.ndarray, name: str):
    """Convert once with VTK All; return the shallow topology and nodal array."""
    from vtkmodules.util.numpy_support import numpy_to_vtk
    from vtkmodules.vtkCommonDataModel import vtkUnstructuredGrid
    from vtkmodules.vtkFiltersCore import vtkCellDataToPointData

    volume = vtkUnstructuredGrid()
    volume.ShallowCopy(vtk_mesh)
    cell_vectors = numpy_to_vtk(xyz, deep=False)
    cell_vectors.SetName(name)
    volume.GetCellData().AddArray(cell_vectors)
    converter = vtkCellDataToPointData()
    converter.SetProcessAllArrays(False)
    converter.AddCellDataArray(name)
    converter.SetPassCellData(False)
    converter.SetContributingCellOption(vtkCellDataToPointData.All)
    converter.SetInputData(volume)
    converter.Update()
    converted = converter.GetOutput()
    nodal = _array(converted.GetPointData(), name)
    if nodal is None or nodal.shape != (vtk_mesh.GetNumberOfPoints(), 3) or not np.isfinite(nodal).all():
        raise RuntimeError("vtkCellDataToPointData did not return finite nodal xyz velocity")
    converted.GetPointData().SetActiveVectors(name)
    return converted, nodal


def _incident_sample(vtk_mesh, xyz, point_id: int) -> tuple[int, np.ndarray | None]:
    """Independently enumerate this node's incident volume cells."""
    from vtkmodules.vtkCommonCore import vtkIdList

    cells = vtkIdList()
    vtk_mesh.GetPointCells(int(point_id), cells)
    count = cells.GetNumberOfIds()
    if not count:
        return 0, None
    ids = [cells.GetId(i) for i in range(count)]
    return count, xyz[ids].mean(axis=0)


def _node_check(vtk_mesh, xyz, nodal, stream: dict) -> dict:
    wanted = min(NODE_CHECK_COUNT, vtk_mesh.GetNumberOfPoints())
    candidates = np.unique(np.linspace(0, vtk_mesh.GetNumberOfPoints() - 1, wanted * 2, dtype=np.int64))
    samples = []
    for point_id in candidates:
        count, explicit = _incident_sample(vtk_mesh, xyz, int(point_id))
        if not count:
            continue
        vtk_value = nodal[point_id]
        error = np.abs(explicit - vtk_value)
        tolerance = float(stream["node_atol_m_s"]) + float(stream["node_rtol"]) * np.abs(explicit)
        samples.append({"point_id": int(point_id), "incident_cell_count": count,
                        "explicit_mean_m_s": explicit.tolist(), "vtk_mean_m_s": vtk_value.tolist(),
                        "component_abs_error_m_s": error.tolist(), "tolerance_m_s": tolerance.tolist(),
                        "max_tolerance_ratio": float(np.max(error / tolerance)),
                        "ok": bool(np.all(error <= tolerance))})
        if len(samples) == wanted:
            break
    if not samples:
        raise ValueError("no audit node has an incident volume cell")
    return {"method": "vtkCellDataToPointData(All) vs explicit vtk point incident cells and arithmetic mean",
            "sample_count": len(samples), "orphan_point_count": None,
            "boundary_policy": "Incident volume cells only; no boundary face velocity or wall BC is imposed.",
            "max_abs_error_m_s": max(max(row["component_abs_error_m_s"]) for row in samples),
            "max_tolerance_ratio": max(row["max_tolerance_ratio"] for row in samples),
            "samples": samples, "qualified": len(samples) == wanted and all(row["ok"] for row in samples)}


def _trace(vtk_mesh, seeds, stream: dict, direction: str, vector_name: str):
    from vtkmodules.vtkCommonCore import vtkPoints
    from vtkmodules.vtkCommonDataModel import vtkDataObject, vtkPolyData
    from vtkmodules.vtkFiltersFlowPaths import vtkStreamTracer

    seed_points = vtkPoints()
    for seed in seeds:
        seed_points.InsertNextPoint(*[float(value) for value in seed])
    source = vtkPolyData()
    source.SetPoints(seed_points)

    tracer = vtkStreamTracer()
    tracer.SetInputData(vtk_mesh)
    tracer.SetSourceData(source)
    tracer.SetInputArrayToProcess(
        0, 0, 0, vtkDataObject.FIELD_ASSOCIATION_POINTS, vector_name
    )
    tracer.SetIntegratorType(vtkStreamTracer.RUNGE_KUTTA45)
    if direction == "forward":
        tracer.SetIntegrationDirectionToForward()
    elif direction == "backward":
        tracer.SetIntegrationDirectionToBackward()
    else:
        raise ValueError(f"unsupported integration direction {direction!r}")
    tracer.SetIntegrationStepUnit(vtkStreamTracer.LENGTH_UNIT)
    tracer.SetInitialIntegrationStep(float(stream["initial_step_m"]))
    tracer.SetMinimumIntegrationStep(float(stream["min_step_m"]))
    tracer.SetMaximumIntegrationStep(float(stream["max_step_m"]))
    tracer.SetMaximumPropagation(float(stream["max_length_m"]))
    tracer.SetMaximumNumberOfSteps(int(stream["max_steps"]))
    tracer.SetMaximumError(float(stream["max_error"]))
    tracer.SetTerminalSpeed(float(stream["terminal_speed_m_s"]))
    tracer.SetComputeVorticity(False)
    tracer.SetForceSerialExecution(True)
    tracer.Update()
    return tracer.GetOutput(), int(tracer.GetIntegratorType())


def _summary(values) -> dict:
    array = np.asarray(values, dtype=float).ravel()
    finite = array[np.isfinite(array)]
    if finite.size == 0:
        return {"count": 0, "min": None, "median": None, "max": None}
    return {
        "count": int(finite.size),
        "min": float(finite.min()),
        "median": float(np.median(finite)),
        "max": float(finite.max()),
    }


def _assess_lines(output, seeds, stream: dict, *, direction: str, vector_name: str,
                  expected_x_sign: int | None = None, nearest_nodes=None,
                  include_point_ids: bool = False) -> dict:
    points = (
        np.empty((0, 3), dtype=float)
        if output.GetPoints() is None
        else _point_coordinates(output)
    )
    point_count = int(points.shape[0])
    integration_time = _array(output.GetPointData(), "IntegrationTime")
    velocity = _array(output.GetPointData(), vector_name)
    velocity = (
        np.empty((0, 3), dtype=float)
        if velocity is None
        else np.asarray(velocity, dtype=float).reshape(-1, 3)
    )
    seed_ids = _array(output.GetCellData(), "SeedIds")
    seed_ids = np.empty((0,), dtype=np.int64) if seed_ids is None else np.asarray(seed_ids).ravel().astype(np.int64)
    reasons = _array(output.GetCellData(), "ReasonForTermination")
    reasons = np.empty((0,), dtype=np.int64) if reasons is None else np.asarray(reasons).ravel().astype(np.int64)
    cell_count = int(output.GetNumberOfCells())

    records = []
    point_ids_by_seed = {}
    for seed_index, seed in enumerate(seeds):
        seed_array = np.asarray(seed, dtype=float)
        matches = np.flatnonzero(seed_ids == seed_index)
        record = {
            "seed_id": seed_index,
            "seed_m": seed_array.tolist(),
            "direction": direction,
            "vtk_cell_count_for_seed": int(matches.size),
        }
        if matches.size != 1:
            record.update({
                "qualified": False,
                "failure": "missing seed" if matches.size == 0 else "duplicate streamline for seed",
                "reason_code": None,
                "reason": None,
            })
            records.append(record)
            continue

        cell = output.GetCell(int(matches[0]))
        ids = np.asarray(
            [cell.GetPointId(index) for index in range(cell.GetNumberOfPoints())], dtype=np.int64
        )
        if include_point_ids:
            point_ids_by_seed[seed_index] = ids.tolist()
        reason_code = int(reasons[matches[0]])
        reason = REASON_NAMES.get(reason_code, f"UNKNOWN_{reason_code}")
        record["reason_code"] = reason_code
        record["reason"] = reason
        record["point_count"] = int(ids.size)
        record["point_id_first"] = int(ids[0]) if ids.size else None
        record["point_id_last"] = int(ids[-1]) if ids.size else None
        if ids.size < 2 or ids.max() >= point_count:
            record.update({"qualified": False, "failure": "empty or invalid polyline"})
            records.append(record)
            continue

        line_points = points[ids]
        direction_sign = 1 if direction == "forward" else -1
        line_velocity = velocity[ids]
        line_time = (
            direction_sign * np.asarray(integration_time, dtype=float)[ids]
            if integration_time is not None and integration_time.size == point_count
            else np.full(ids.size, np.nan)
        )
        displacement = np.diff(line_points, axis=0)
        segment_lengths = np.linalg.norm(displacement, axis=1)
        time_steps = np.diff(line_time)
        usable = segment_lengths > 0
        tangents = displacement[usable] / segment_lengths[usable, None]
        midpoint_velocity = 0.5 * (line_velocity[:-1][usable] + line_velocity[1:][usable])
        midpoint_speed = np.linalg.norm(midpoint_velocity, axis=1)
        valid_mid = midpoint_speed > 0
        alignment = np.full(int(usable.sum()), np.nan)
        if valid_mid.any():
            alignment[valid_mid] = np.einsum(
                "ij,ij->i", tangents[valid_mid],
                direction_sign * midpoint_velocity[valid_mid] / midpoint_speed[valid_mid, None]
            )
        finite_alignment = alignment[np.isfinite(alignment)]
        min_alignment = float(finite_alignment.min()) if finite_alignment.size else None
        start_error = float(np.linalg.norm(line_points[0] - seed_array))
        end_point = line_points[-1]
        end_x = float(end_point[0])
        terminal_speed = float(np.linalg.norm(line_velocity[-1]))
        arc_length = float(segment_lengths[np.isfinite(segment_lengths)].sum())
        elapsed = float(line_time[-1] - line_time[0])
        nearest = None if nearest_nodes is None else nearest_nodes[seed_index]

        reason_ok = (
            reason in ACCEPTABLE_TERMINATIONS
            or (reason == "STAGNATION" and terminal_speed <= float(stream["terminal_speed_m_s"]))
        )
        checks = {
            "non_empty_polyline": bool(ids.size >= 2),
            "start_position": bool(start_error <= float(stream["seed_atol_m"])),
            "finite_geometry_and_velocity": bool(
                np.isfinite(line_points).all() and np.isfinite(line_velocity).all()
            ),
            "tangent_alignment": bool(
                finite_alignment.size == usable.sum() and finite_alignment.size > 0
                and min_alignment >= float(stream["min_tangent_cos"])
            ),
            "monotone_elapsed_time": bool(
                np.isfinite(line_time).all() and np.all(time_steps >= 0)
            ),
            "length_cap": bool(arc_length <= float(stream["max_length_m"]) + float(stream["seed_atol_m"])),
            "termination": bool(reason_ok),
            "x_direction": bool(expected_x_sign is None or expected_x_sign * end_x > 0),
        }
        record.update({
            "start_point_m": line_points[0].tolist(),
            "end_point_m": end_point.tolist(),
            "start_row_check": {
                "source": "first vtkStreamTracer geometry row and interpolated SV_VELOCITY point data",
                "seed_m": seed_array.tolist(),
                "first_point_m": line_points[0].tolist(),
                "position_error_m": start_error,
                "start_speed_from_vtk_m_s": float(np.linalg.norm(line_velocity[0])),
                "nearest_input_node": nearest,
                "qualified": bool(start_error <= float(stream["seed_atol_m"])),
            },
            "emitted_segments": int(segment_lengths.size),
            "arc_length_m": arc_length,
            "integration_time_s": elapsed,
            "terminal_speed_m_s": terminal_speed,
            "step_length_m": _summary(segment_lengths),
            "step_time_s": _summary(time_steps),
            "min_tangent_cos": min_alignment,
            "maximum_error_m": float(stream["max_error"]),
            "observed_rk45_error_m": None,
            "error_note": "vtkStreamTracer exports configured maximum_error, not a per-line local error",
            "step_limit_reached": bool(reason == "OUT_OF_STEPS"),
            "checks": checks,
            "qualified": bool(all(checks.values())),
        })
        records.append(record)

    seed_ids_list = seed_ids.tolist()
    all_seeds_covered = bool(
        set(seed_ids_list) == set(range(len(seeds)))
        and len(seed_ids_list) == len(seeds)
    )
    result = {
        "direction": direction,
        "candidate_seed_count": len(seeds),
        "vtk_line_cell_count": cell_count,
        "vtk_output_point_count": point_count,
        "seed_ids": seed_ids_list,
        "all_candidate_seeds_covered": all_seeds_covered,
        "lines": records,
        "qualified": bool(all_seeds_covered and all(row["qualified"] for row in records)),
    }
    if include_point_ids:
        result["point_ids"] = point_ids_by_seed
    return result


def _geometric_prefix(raw, limit_m: float, vector_name: str):
    """Take only complete finite prefixes, clipping the final segment in space."""
    import pyvista as pv

    source = pv.wrap(raw)
    parts, velocities, times, connectivity, seeds, reasons, receipts = [], [], [], [], [], [], []
    offset = 0
    for index in range(source.n_cells):
        cell = source.GetCell(index)
        ids = [cell.GetPointId(j) for j in range(cell.GetNumberOfPoints())]
        points = np.asarray(source.points[ids], dtype=float)
        vectors = np.asarray(source.point_data[vector_name][ids], dtype=float)
        time = np.asarray(source.point_data["IntegrationTime"][ids], dtype=float)
        seed = int(source.cell_data["SeedIds"][index])
        original_reason = int(source.cell_data["ReasonForTermination"][index])
        lengths = np.r_[0., np.cumsum(np.linalg.norm(np.diff(points, axis=0), axis=1))]
        last = int(np.searchsorted(lengths, limit_m))
        reached = last < len(lengths) and np.isfinite(points[:last + 1]).all()
        receipts.append({"seed_id": seed, "raw_reason_code": original_reason,
                         "raw_reason": REASON_NAMES.get(original_reason, "UNKNOWN"),
                         "raw_exported_length_m": float(lengths[-1]),
                         "reached_geometric_cap": bool(reached)})
        if reached:
            fraction = (limit_m - lengths[last - 1]) / (lengths[last] - lengths[last - 1])
            points[last] = points[last - 1] + fraction * (points[last] - points[last - 1])
            vectors[last] = vectors[last - 1] + fraction * (vectors[last] - vectors[last - 1])
            time[last] = time[last - 1] + fraction * (time[last] - time[last - 1])
            points, vectors, time = points[:last + 1], vectors[:last + 1], time[:last + 1]
        n = len(points)
        connectivity.extend((n, *range(offset, offset + n)))
        offset += n
        parts.append(points)
        velocities.append(vectors)
        times.append(time)
        seeds.append(seed)
        reasons.append(GEOMETRIC_CAP if reached else original_reason)
    if not parts:
        return raw, receipts
    output = pv.PolyData(np.concatenate(parts), lines=np.asarray(connectivity), force_float=False)
    output.point_data[vector_name] = np.concatenate(velocities)
    output.point_data["IntegrationTime"] = np.concatenate(times)
    output.cell_data["SeedIds"] = seeds
    output.cell_data["ReasonForTermination"] = reasons
    return output, receipts


def line_geometry(line_point_ids, points, values) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build VTK-compatible [2,a,b] line cells with one shared point per vertex."""
    point_array = np.asarray(points, dtype=float).reshape(-1, 3)
    value_array = np.asarray(values, dtype=float).ravel()
    vertices: list[np.ndarray] = []
    scalars: list[float] = []
    connectivity: list[list[int]] = []
    for ids in line_point_ids:
        local_ids = [int(point_id) for point_id in ids]
        if len(local_ids) < 2:
            continue
        offset = len(vertices)
        for point_id in local_ids:
            vertices.append(point_array[point_id])
            scalars.append(float(value_array[point_id]))
        for index in range(len(local_ids) - 1):
            connectivity.append([2, offset + index, offset + index + 1])
    return (
        np.asarray(vertices, dtype=float).reshape(-1, 3),
        np.asarray(connectivity, dtype=np.int64).reshape(-1, 3),
        np.asarray(scalars, dtype=float),
    )


def analytic_checks() -> dict:
    """Small-grid, independently computable checks for conversion and RK45 tracing."""
    import pyvista as pv

    tolerance = 1e-6

    grid = pv.ImageData(dimensions=(3, 2, 2), spacing=(1, 1, 1), origin=(0, 0, 0)).cast_to_unstructured_grid()
    centres = grid.cell_centers().points
    cell_vectors = np.column_stack((centres[:, 0], np.zeros(len(centres)), np.zeros(len(centres))))
    _, converted_values = _convert_to_nodes(grid, cell_vectors, "ANALYTIC_V")
    sample_ids = np.array([0, 4, 11], dtype=np.int64)
    count_and_mean = [_incident_sample(grid, cell_vectors, int(point)) for point in sample_ids]
    counts = [count for count, _ in count_and_mean]
    explicit = np.stack([value for _, value in count_and_mean])
    vtk_values = converted_values[sample_ids]
    conversion_error = float(np.abs(explicit - vtk_values).max())
    cell_to_point = {
        "grid": "2x1x1 unit hexes; cell vector (x_centre, 0, 0) m/s",
        "conversion": {"method": "vtkCellDataToPointData(All)"},
        "point_ids": sample_ids.tolist(),
        "incident_cell_counts": counts,
        "explicit_means_m_s": explicit.tolist(),
        "vtk_means_m_s": vtk_values.tolist(),
        "max_abs_error_m_s": conversion_error,
        "ok": bool(
            counts == [1, 2, 1]
            and np.allclose(explicit[:, 0], [0.5, 1.0, 1.5], rtol=0, atol=tolerance)
            and conversion_error <= tolerance
        ),
    }

    uniform = pv.ImageData(
        dimensions=(11, 11, 11), spacing=(1, 1, 1), origin=(-5, -5, -5)
    ).cast_to_unstructured_grid()
    vectors = np.zeros((uniform.n_points, 3), dtype=float)
    vectors[:, 0] = 2.0
    uniform.point_data[VECTOR_NAME] = vectors
    uniform.set_active_vectors(VECTOR_NAME)

    stream = {
        "seeds_m": [[0.0, 0.0, 0.0]],
        "direction": "forward",
        "integrator_type": 45,
        "max_length_m": 4.0,
        "initial_step_m": 0.1,
        "min_step_m": 0.025,
        "max_step_m": 0.25,
        "max_steps": 1000,
        "max_error": 1e-6,
        "terminal_speed_m_s": 1e-3,
        "seed_atol_m": 1e-6,
        "min_tangent_cos": 0.99,
        "node_atol_m_s": 1e-9,
        "node_rtol": 0.0,
    }
    directions = {}
    for name, sign in (("forward", 1), ("backward", -1)):
        output, integrator_type = _trace(uniform, stream["seeds_m"], stream, name, VECTOR_NAME)
        assessed = _assess_lines(
            output, stream["seeds_m"], stream, direction=name, vector_name=VECTOR_NAME,
            expected_x_sign=sign,
        )
        line = assessed["lines"][0]
        end_x = float(line.get("end_point_m", [float("nan")])[0])
        elapsed = line.get("integration_time_s")
        directions[name] = {
            "field": "uniform u = (2, 0, 0) m/s; domain x,y,z in [-5, 5] m",
            "seed_m": stream["seeds_m"][0],
            "vtk_rk45_enum": integrator_type,
            "end_point_m": line.get("end_point_m"),
            "end_x_m": end_x,
            "integration_time_s": elapsed,
            "reason": line.get("reason"),
            "assessment": assessed,
            "ok": bool(
                assessed["qualified"]
                and integrator_type == VTK_RK45_ENUM_VALUE
                and abs(abs(end_x) - 4.0) <= 0.25
                and elapsed is not None
                and abs(elapsed - 2.0) <= 0.2
                and sign * end_x > 0
            ),
        }

    outside_seed = [[100.0, 0.0, 0.0]]
    try:
        outside_output, _ = _trace(uniform, outside_seed, stream, "forward", VECTOR_NAME)
        outside_assessed = _assess_lines(
            outside_output, outside_seed, stream, direction="forward", vector_name=VECTOR_NAME
        )
        outside = {
            "seed_m": outside_seed[0],
            "vtk_line_cell_count": outside_assessed["vtk_line_cell_count"],
            "qualified": outside_assessed["qualified"],
            "ok": bool(not outside_assessed["qualified"]),
            "note": "An out-of-domain seed must not be reported as a successful streamline.",
        }
    except Exception as exc:  # a rejected out-of-domain seed is still a passing analytic check
        outside = {
            "seed_m": outside_seed[0],
            "error": f"{type(exc).__name__}: {exc}",
            "ok": False,
            "note": "VTK must reject the out-of-domain seed without claiming a line.",
        }

    return {
        "qualified": bool(
            cell_to_point["ok"]
            and directions["forward"]["ok"]
            and directions["backward"]["ok"]
            and outside["ok"]
        ),
        "shape": ANALYTIC_SHAPE,
        "tolerance": tolerance,
        "cell_to_point": cell_to_point,
        "forward": directions["forward"],
        "backward": directions["backward"],
        "outside": outside,
    }


def execute(run: Path, mesh) -> dict:
    """Trace the frozen seeds on one VTK volume block and write bounded evidence."""
    run = Path(run).resolve()
    result = {
        "qualified": False,
        "route": "host-vtk-cff vtkStreamTracer RK45 (offline, no Fluent session)",
        "analytic": None,
        "errors": [],
        "limitations": [
            "Steady streamlines are integral curves of the frozen saved velocity field, not transient pathlines or particle residence times.",
            "The 45 m cap is a bounded extraction, not full-domain coverage or proof of complete mixing.",
            "Nodal velocity is an equal-weight mean of incident volume-cell centres; it does not enforce wall no-penetration or prove boundary-face values.",
            "Evidence applies only to the frozen zone, set, phase, CFF pair and step tolerances in run.json.",
        ],
    }
    try:
        analytic = analytic_checks()
        result["analytic"] = analytic
        if not analytic["qualified"]:
            result["errors"].append("analytic streamline capability checks are not qualified")

        contract_document = load(run / "run.json")
        contract = velocity_contract(run)
        scope = contract["scope"]
        stream = contract["stream"]
        result.update({
            "run_id": contract_document.get("run_id"),
            "scope": scope,
            "field": {
                "cell_arrays": list(COMPONENTS),
                "composition": "xyz = (SV_U, SV_V, SV_W) in m/s",
                "cell_to_point": (
                    "At each represented node vtkCellDataToPointData(All) computes the equal-weight "
                    "mean of incident volume-cell vectors (no boundary face values)."
                ),
                "node_check": None,
            },
            "settings": {
                "direction": stream["direction"],
                "integrator": "RUNGE_KUTTA45",
                "integrator_type_contract": int(stream["integrator_type"]),
                "vtk_integrator_type_enum": VTK_RK45_ENUM_VALUE,
                "step_unit": "LENGTH_UNIT (physical m)",
                "initial_step_m": float(stream["initial_step_m"]),
                "minimum_step_m": float(stream["min_step_m"]),
                "maximum_step_m": float(stream["max_step_m"]),
                "max_length_m": float(stream["max_length_m"]),
                "max_steps": int(stream["max_steps"]),
                "maximum_error_m": float(stream["max_error"]),
                "terminal_speed_m_s": float(stream["terminal_speed_m_s"]),
                "error_note": "Configured maximum_error only; vtkStreamTracer does not export per-line RK45 error.",
            },
        })

        vtk_mesh = _as_vtk(mesh)
        n_cells = int(vtk_mesh.GetNumberOfCells())
        if n_cells != contract["expected_cell_count"]:
            raise ValueError(
                f"cell count {n_cells} differs from frozen scope {contract['expected_cell_count']}"
            )
        result["field"].update({
            "cell_count": n_cells,
            "point_count": int(vtk_mesh.GetNumberOfPoints()),
            "bounds_m": [float(value) for value in vtk_mesh.GetBounds()],
        })

        started = perf_counter()
        xyz = _cell_xyz(vtk_mesh)
        trace_mesh, nodal = _convert_to_nodes(vtk_mesh, xyz, VECTOR_NAME)
        node_check = _node_check(vtk_mesh, xyz, nodal, stream)
        result["field"]["node_check"] = node_check
        del xyz
        result["timings_s"] = {"cell_to_point": round(perf_counter() - started, 6)}

        started = perf_counter()
        seeds = contract["seeds_m"]
        buffer_m = float(stream.get("vtk_buffer_m", 0))
        if not np.isfinite(buffer_m) or buffer_m < 0:
            raise ValueError("invalid frozen integration buffer")
        integrator = {**stream, "max_length_m": float(stream["max_length_m"]) + buffer_m}
        result["settings"]["vtk_maximum_propagation_m"] = integrator["max_length_m"]
        raw_output, integrator_type = _trace(trace_mesh, seeds, integrator, "forward", VECTOR_NAME)
        output = raw_output
        if buffer_m:
            import pyvista as pv

            pv.wrap(raw_output).save(run / "derived/stack-streamlines-raw.vtp")
            output, raw_lines = _geometric_prefix(raw_output, float(stream["max_length_m"]), VECTOR_NAME)
            result["raw_trace"] = {"source": "derived/stack-streamlines-raw.vtp", "lines": raw_lines,
                                   "rule": "accepted interval ends at exact emitted polyline arclength; terminal segment, time and vector linearly interpolated"}
        nearest_nodes = []
        for seed in seeds:
            point_id = int(trace_mesh.FindPoint([float(value) for value in seed]))
            if point_id >= 0:
                value = nodal[point_id]
                nearest_nodes.append({
                    "point_id": point_id,
                    "nearest_node_mean_speed_m_s": float(np.linalg.norm(value)),
                    "basis": "converted nodal speed at nearest input node; provenance only",
                })
            else:
                nearest_nodes.append(None)
        assessed = _assess_lines(
            output, seeds, stream, direction="forward", vector_name=VECTOR_NAME,
            nearest_nodes=nearest_nodes, include_point_ids=True,
        )
        if buffer_m and not all(row["reason_code"] == GEOMETRIC_CAP for row in assessed["lines"]):
            assessed["qualified"] = False  # short/error traces cannot complete the revised contract
        point_ids_by_seed = assessed.pop("point_ids")
        result["timings_s"]["streamline"] = round(perf_counter() - started, 6)
        result["settings"]["integrator_verified"] = bool(
            integrator_type == VTK_RK45_ENUM_VALUE
        )
        result["streamlines"] = assessed

        del nodal, trace_mesh

        import pyvista as pv

        (run / "derived").mkdir(parents=True, exist_ok=True)
        pv.wrap(output).save(run / "derived" / "stack-streamlines.vtp")
        result["artifacts"] = {"streamlines_vtp": "derived/stack-streamlines.vtp"}

        if assessed["qualified"]:
            output_points = _point_coordinates(output)
            output_velocity = np.asarray(_array(output.GetPointData(), VECTOR_NAME), dtype=float).reshape(-1, 3)
            speeds = np.linalg.norm(output_velocity, axis=1)
            vertices, connectivity, speeds = line_geometry(
                [point_ids_by_seed[index] for index in sorted(point_ids_by_seed)],
                output_points,
                speeds,
            )
            finite = speeds[np.isfinite(speeds)]
            value_range = [float(finite.min()), float(finite.max())] if finite.size else [None, None]
            base = run / "extract-stream"
            base.mkdir(parents=True, exist_ok=True)
            np.savez_compressed(
                base / "streamlines.npz", vertices=vertices, connectivity=connectivity.ravel(), values=speeds
            )
            scene = {
                "name": "stack-steady-streamlines",
                "kind": "contour",
                "field": "speed",
                "units": "m/s",
                "surfaces": ["stack:steady-streamlines"],
                "view": "isometric",
                "triad": True,
                "node_values": True,
                "line_width": 4,
                "title": "Stack | steady streamlines seeded at y = 30 m, forward 45 m cap",
                "bar_title": "Nodal |U| [m/s], equal incident-cell mean",
                "time_or_set": f"set {scope['set_id']}, {scope['phase']}",
                "distribution": {"endpoint_fraction": 0.02, "near_endpoint_warn_fraction": 0.25},
                "note": "Steady integral curves, not transient pathlines; no wall no-penetration claim.",
            }
            manifest = {
                "schema_version": 1,
                "stage": "extract",
                "route": "host-vtk-cff RK45 with explicit equal-incident-cell nodal velocity",
                "case": next(row for row in contract_document["inputs"] if row["role"] == "case"),
                "data": next(row for row in contract_document["inputs"] if row["role"] == "data"),
                "scenes": [{
                    "scene": scene,
                    "range": value_range,
                    "range_source": "auto",
                    "surfaces": [{
                        "surface": scene["surfaces"][0],
                        "npz": "streamlines.npz",
                        "field": "speed",
                        "association": "node",
                        "value_count": int(speeds.size),
                        "finite": int(finite.size),
                        "min": value_range[0],
                        "max": value_range[1],
                    }],
                }],
            }
            save(base / "manifest.json", manifest)
            result["artifacts"].update({
                "manifest": "extract-stream/manifest.json",
                "npz": "extract-stream/streamlines.npz",
            })
        else:
            result["artifacts"]["extract_stream"] = "not written: not all candidate seeds qualified"

        result["qualified"] = bool(
            analytic["qualified"]
            and node_check["qualified"]
            and assessed["qualified"]
            and result["settings"]["integrator_verified"]
        )
    except Exception as exc:
        result["errors"].append(f"{type(exc).__name__}: {exc}")
        result["qualified"] = False

    save(run / "derived" / "streamline-results.json", result)
    return result

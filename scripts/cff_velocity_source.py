"""Frozen stack cell-velocity scope: VTK/HDF5 native proof and offline DPF proof.

Every function is an importable worker.  Only the standard library is imported at
module scope: the ``.venv-dpf`` interpreter has PyDPF but neither PyVista, VTK nor
h5py, while the host ``.venv`` has the latter three but no PyDPF.  The DPF entry
point therefore never imports PyVista or h5py; it consumes a single float64 .npy
that :func:`inspect_native` wrote from the *direct HDF5* velocity sections.

CLI (the DPF form is what the bounded worker launches)::

    .venv/Scripts/python.exe scripts/cff_velocity_source.py native <RUN>
    .venv-dpf/Scripts/python.exe scripts/cff_velocity_source.py dpf <RUN>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
COMPONENTS = ('SV_U', 'SV_V', 'SV_W')  # Fluent global x, y, z; never a magnitude
RESULT_OPERATOR = 'result.velocity'
VELOCITY_UNITS = 'm/s'
LENGTH_UNITS = 'm'
CHUNK = 1 << 17
VTK_SOURCE = 'https://github.com/Kitware/VTK/blob/v9.5.2/IO/FLUENTCFF/vtkFLUENTCFFReader.cxx'
NATIVE_REPORT = 'derived/velocity-native.json'
DPF_REPORT = 'derived/velocity-dpf.json'
INTERMEDIATE = 'derived/velocity-native-xyz.npy'

REQUIRED_SCOPE = ('zone_id', 'zone_name', 'cell_id_first', 'cell_id_last',
                  'set_id', 'phase', 'velocity_units', 'length_units')
REQUIRED_TOLERANCE = ('atol_m_s', 'rtol', 'near_zero_m_s', 'coordinates_atol_m')


# --------------------------------------------------------------------- helpers

def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x', encoding='utf-8') as stream:
        json.dump(_json_safe(data), stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write('\n')


def load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _json_safe(value):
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
    if hasattr(value, 'item'):  # numpy scalar
        return _json_safe(value.item())
    if isinstance(value, Path):
        return str(value)
    return str(value)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1 << 20), b''):
            digest.update(block)
    return digest.hexdigest()


def _stat(path: Path) -> dict:
    st = Path(path).stat()
    return {'path': str(Path(path)), 'size': int(st.st_size), 'mtime_ns': int(st.st_mtime_ns)}


def _attr1(value) -> int:
    try:
        return int(value[0])
    except (TypeError, IndexError):
        return int(value)


def _sections(group) -> list[tuple[int, int, object]]:
    """List a sectioned CFF group as ``[(minId, maxId, dataset), ...]`` by minId."""
    rows = []
    for key in group.keys():
        item = group[key]
        try:
            rows.append((_attr1(item.attrs['minId']), _attr1(item.attrs['maxId']), item))
        except KeyError as exc:
            raise ValueError(f'{group.name}/{key}: missing minId/maxId') from exc
    rows.sort(key=lambda row: (row[0], row[1]))
    return rows


def _check_coverage(sections: list[tuple[int, int, object]], first: int, last: int, what: str) -> None:
    """Require sections to cover the contiguous cell/node id interval once."""
    cursor = int(first)
    for lo, hi, _ in sections:
        if lo != cursor or hi < lo:
            raise ValueError(f'{what}: sections do not cover {first}..{last} (gap at {cursor}); got {lo}..{hi}')
        cursor = hi + 1
    if cursor != int(last) + 1:
        raise ValueError(f'{what}: sections cover {first}..{cursor - 1}, expected {first}..{last}')


def load_contract(run: Path) -> dict:
    """Read and validate the frozen single-zone velocity scope from run.json."""
    document = load(Path(run) / 'run.json')
    frozen = document.get('velocity_contract')
    if not isinstance(frozen, dict):
        raise ValueError('run.json has no velocity_contract')
    scope = frozen.get('scope')
    tol = frozen.get('velocity_tolerance')
    if not isinstance(scope, dict) or not isinstance(tol, dict):
        raise ValueError('velocity_contract needs scope and velocity_tolerance objects')
    missing_scope = [key for key in REQUIRED_SCOPE if key not in scope]
    missing_tol = [key for key in REQUIRED_TOLERANCE if key not in tol]
    if missing_scope or missing_tol:
        raise ValueError(f'velocity_contract missing scope={missing_scope} tolerance={missing_tol}')
    if scope['velocity_units'] != VELOCITY_UNITS or scope['length_units'] != LENGTH_UNITS:
        raise ValueError('frozen units must be m/s and m')
    if not (isinstance(scope['cell_id_first'], int) and isinstance(scope['cell_id_last'], int)
            and 1 <= scope['cell_id_first'] <= scope['cell_id_last']):
        raise ValueError('frozen cell id interval is invalid')
    if not (0 <= float(tol['atol_m_s']) and 0 <= float(tol['rtol']) and 0 <= float(tol['near_zero_m_s'])
            and 0 <= float(tol['coordinates_atol_m'])):
        raise ValueError('frozen tolerances must be nonnegative')
    if isinstance(scope['zone_id'], bool) or not isinstance(scope['zone_id'], int):
        raise ValueError('frozen zone_id must be an integer (single volume zone)')
    return {'scope': dict(scope), 'tolerance': dict(tol), 'raw': frozen}


def _inputs(run: Path) -> dict[str, dict]:
    document = load(Path(run) / 'run.json')
    raw = document.get('inputs')
    if isinstance(raw, dict):
        rows = [{**value, 'role': key} for key, value in raw.items() if isinstance(value, dict)]
    elif isinstance(raw, list):
        rows = [row for row in raw if isinstance(row, dict)]
    else:
        raise ValueError('run.json inputs must be a role map or a list of records')
    out = {row.get('role'): row for row in rows if row.get('role') in ('case', 'data')}
    if set(out) != {'case', 'data'}:
        raise ValueError('run.json needs exactly one case and one data input')
    return out


def _resolve(run: Path, value: str) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path.resolve()
    for base in (Path(run), ROOT):
        candidate = (base / path).resolve()
        if candidate.exists():
            return candidate
    return (Path(run) / path).resolve()


def input_paths(run: Path) -> dict[str, Path]:
    rows = _inputs(run)
    return {role: _resolve(run, row['path']) for role, row in rows.items()}


def _check_manifest_hashes(run: Path) -> list[dict]:
    rows = _inputs(run)
    checks = []
    for role in ('case', 'data'):
        expected = rows[role].get('sha256')
        actual = _sha256(_resolve(run, rows[role]['path']))
        checks.append({'role': role, 'expected': expected, 'actual': actual,
                       'match': isinstance(expected, str) and expected.lower() == actual})
    return checks


def _unit_ok(value, expected: str) -> bool:
    normalized = str(value).strip().lower().replace(' ', '').replace('·', '*')
    return normalized in {expected.replace(' ', ''), 'm*s^-1', 'm*s**-1', 'ms^-1'}


def _compare_arrays(observed, reference, tol: dict, component: str) -> dict:
    """Elementwise, tolerance-gated comparison of one velocity component."""
    import numpy as np

    obs = np.asarray(observed, dtype=np.float64)
    ref = np.asarray(reference, dtype=np.float64)
    result = {'component': component, 'units': VELOCITY_UNITS,
              'tolerances': dict(tol), 'shape_observed': list(obs.shape),
              'shape_reference': list(ref.shape)}
    if obs.shape != ref.shape:
        result.update(count=None, finite_count=None, non_finite_count=None,
                      verdict='FAIL', reason='shape mismatch')
        return result
    count = int(ref.size)
    finite_obs = np.isfinite(obs)
    finite_ref = np.isfinite(ref)
    finite = finite_obs & finite_ref
    result.update(count=count, finite_count=int(finite.sum()),
                  non_finite_count=int(count - finite.sum()),
                  non_finite_observed=int(count - finite_obs.sum()),
                  non_finite_reference=int(count - finite_ref.sum()))
    if not bool(finite.all()):
        result.update(verdict='FAIL', reason='non-finite samples block a same-scope comparison')
        return result
    abs_err = np.abs(obs - ref)
    near = float(tol['near_zero_m_s'])
    atol = float(tol['atol_m_s'])
    rtol = float(tol['rtol'])
    with np.errstate(divide='ignore', invalid='ignore'):
        relative = np.where(np.abs(ref) > near, abs_err / np.where(np.abs(ref) > near, np.abs(ref), 1.0), np.nan)
        allowance = atol + rtol * np.where(np.abs(ref) > near, np.abs(ref), 0.0)
    out = abs_err > allowance
    relative_finite = relative[np.isfinite(relative)]
    result.update(
        observed_min=float(obs.min()), observed_max=float(obs.max()),
        observed_mean=float(obs.mean(dtype=np.float64)),
        reference_min=float(ref.min()), reference_max=float(ref.max()),
        reference_mean=float(ref.mean(dtype=np.float64)),
        max_absolute_error=float(abs_err.max()), mean_absolute_error=float(abs_err.mean(dtype=np.float64)),
        max_relative_error=float(relative_finite.max()) if relative_finite.size else None,
        near_zero_count=int(np.count_nonzero(np.abs(ref) <= near)),
        out_of_tolerance_count=int(out.sum()),
        allowance_basis='atol_m_s + rtol*|reference|, or atol_m_s only at/below near_zero_m_s',
        verdict='CONSISTENT' if not bool(out.any()) else 'FAIL',
    )
    return result


def _compare_coordinates(observed, reference, atol_m: float) -> dict:
    """Point-by-point coordinate proof; bounds alone are never sufficient."""
    import numpy as np

    pts = np.asarray(observed, dtype=np.float64)
    ref = np.asarray(reference, dtype=np.float64)
    result = {'shape_observed': list(pts.shape), 'shape_reference': list(ref.shape),
              'axis_allowance_m': float(atol_m)}
    if pts.shape != ref.shape or pts.ndim != 2 or pts.shape[1] != 3:
        result.update(verdict='FAIL', reason='coordinate array shapes differ or are not (N, 3)')
        return result
    max_abs = np.zeros(3, dtype=np.float64)
    non_finite = 0
    outside = 0
    for start in range(0, pts.shape[0], CHUNK):
        a = pts[start:start + CHUNK]
        b = ref[start:start + CHUNK]
        non_finite += int(np.count_nonzero(~np.isfinite(a) | ~np.isfinite(b)))
        with np.errstate(invalid='ignore'):
            diff = np.abs(a - b)
        finite_diff = np.where(np.isfinite(diff), diff, 0.0)
        max_abs = np.maximum(max_abs, finite_diff.max(axis=0))
        outside += int(np.count_nonzero(np.any(diff > atol_m, axis=1)))
    result.update(
        mapping='VTK point i -> HDF5 /meshes/1/nodes/coords section order (node id i+1)',
        verified_elementwise=True, point_count=int(pts.shape[0]),
        max_abs_diff_m=[float(v) for v in max_abs],
        observed_bounds=[float(v) for v in np.concatenate((pts.min(axis=0), pts.max(axis=0)))],
        reference_bounds=[float(v) for v in np.concatenate((ref.min(axis=0), ref.max(axis=0)))],
        non_finite_points=non_finite, out_of_tolerance_points=outside,
        verdict='CONSISTENT' if outside == 0 and non_finite == 0 else 'FAIL',
    )
    return result


# ------------------------------------------------------------------ VTK route

def read_volume(run: Path) -> tuple[object, dict]:
    """Read only SV_U/SV_V/SV_W into one PyVista UnstructuredGrid.

    The three float64 scalar columns stay untouched in ``mesh.cell_data``; no
    assembled vector is added.  This function does not write files or repeat the
    full HDF5 qualification -- consumers reuse the report from inspect_native.
    """
    import importlib.metadata as md
    import numpy as np
    import pyvista as pv
    from vtkmodules.vtkIOFLUENTCFF import vtkFLUENTCFFReader

    contract = load_contract(run)
    scope = contract['scope']
    paths = input_paths(run)
    case, data = paths['case'], paths['data']
    if case.name.removesuffix('.cas.h5') != data.name.removesuffix('.dat.h5'):
        raise ValueError('vtkFLUENTCFFReader must discover the exact sibling data file')

    reader = vtkFLUENTCFFReader()
    errors: list[str] = []
    reader.AddObserver('ErrorEvent', lambda *_: errors.append('vtkFLUENTCFFReader ErrorEvent'))
    reader.SetFileName(str(case))
    started = perf_counter()
    reader.UpdateInformation()
    information_s = perf_counter() - started
    available = [reader.GetCellArrayName(i) for i in range(reader.GetNumberOfCellArrays())]
    if errors:
        raise RuntimeError(f'reader metadata emitted errors: {errors}')
    missing = [name for name in COMPONENTS if name not in available]
    if missing:
        raise RuntimeError(f'required velocity arrays absent: {missing}; available={available[:64]}')
    reader.DisableAllCellArrays()
    for name in COMPONENTS:
        reader.SetCellArrayStatus(name, 1)
    enabled = [name for name in available if reader.GetCellArrayStatus(name)]
    if tuple(enabled) != COMPONENTS:
        raise RuntimeError(f'unexpected reader array selection: {enabled}')

    started = perf_counter()
    reader.Update()
    load_s = perf_counter() - started
    blocks = reader.GetOutput()
    if errors or blocks.GetNumberOfBlocks() != 1:
        raise RuntimeError(f'expected one volume block; errors={errors}, blocks={blocks.GetNumberOfBlocks()}')
    block = blocks.GetBlock(0)
    if not block or not block.IsA('vtkUnstructuredGrid'):
        raise RuntimeError('block 0 is not a vtkUnstructuredGrid')
    mesh = pv.wrap(block)
    if not isinstance(mesh, pv.UnstructuredGrid):
        raise RuntimeError(f'PyVista wrap produced {type(mesh).__name__}')

    expected = scope['cell_id_last'] - scope['cell_id_first'] + 1
    if mesh.n_cells != expected:
        raise RuntimeError(f'cell count {mesh.n_cells} != frozen zone size {expected}')
    arrays = {}
    for name in COMPONENTS:
        array = mesh.cell_data.get(name)
        if array is None or array.ndim != 1 or array.shape[0] != mesh.n_cells:
            raise RuntimeError(f'{name} is not one scalar per volume cell')
        if array.dtype != np.float64:
            raise RuntimeError(f'{name} dtype {array.dtype} is not double precision')
        arrays[name] = {'shape': list(array.shape), 'dtype': str(array.dtype),
                        'number_of_components': 1}
    if any(key not in COMPONENTS for key in mesh.cell_data.keys()):
        raise RuntimeError(f'unexpected extra cell arrays: {list(mesh.cell_data.keys())}')
    metadata = {
        'route': 'host-vtk-cff', 'reader': 'vtkFLUENTCFFReader', 'source': VTK_SOURCE,
        'component_names': list(COMPONENTS), 'assembled_vector': False,
        'versions': {key: md.version(key) for key in ('vtk', 'numpy', 'pyvista')},
        'contract': {'scope': dict(scope), 'velocity_tolerance': dict(contract['tolerance'])},
        'inputs': {'case': str(case), 'data': str(data)},
        'available_cell_array_count': len(available), 'available_cell_arrays': available[:64],
        'available_cell_arrays_truncated': len(available) > 64,
        'enabled_arrays': enabled, 'block_count': 1, 'block_index': 0,
        'zone': dict(scope), 'cell_count': mesh.n_cells, 'point_count': mesh.n_points,
        'cell_data_arrays': arrays, 'bounds': [float(v) for v in mesh.bounds],
        'bounds_units': 'm (Fluent stored mesh coordinates; DPF result-info SI)',
        'timing_s': {'update_information': information_s, 'update': load_s},
        'reader_errors': errors,
    }
    return mesh, metadata


# ---------------------------------------------------------------- native route

def _read_hdf5_velocity(data: Path, scope: dict) -> tuple[dict, dict]:
    import h5py
    import numpy as np

    base = f"/results/{scope['set_id']}/{scope['phase']}/cells"
    count = scope['cell_id_last'] - scope['cell_id_first'] + 1
    arrays: dict[str, object] = {}
    descriptions = {}
    with h5py.File(data, 'r') as dat:
        group = dat[base]
        absent = [name for name in COMPONENTS if name not in group]
        if absent:
            raise RuntimeError(f'{base} lacks {absent}')
        for name in COMPONENTS:
            sections = _sections(group[name])
            _check_coverage(sections, scope['cell_id_first'], scope['cell_id_last'], f'{base}/{name}')
            array = np.empty(count, dtype=np.float64)
            dtype = None
            for lo, hi, section in sections:
                chunk = np.asarray(section[...], dtype=np.float64).ravel()
                if chunk.size != hi - lo + 1:
                    raise ValueError(f'{base}/{name}/{section.name}: unexpected size {chunk.size}')
                array[lo - scope['cell_id_first']:hi - scope['cell_id_first'] + 1] = chunk
                dtype = dtype or str(section.dtype)
            arrays[name] = array
            descriptions[name] = {'path': f'{base}/{name}', 'dtype': dtype,
                                  'sections': [[lo, hi] for lo, hi, _ in sections]}
    return arrays, descriptions


def _read_hdf5_nodes(case: Path) -> tuple[object, dict]:
    import h5py
    import numpy as np

    with h5py.File(case, 'r') as cas:
        mesh_root = cas['meshes/1']
        node_count = _attr1(mesh_root.attrs['nodeCount'])
        sections = _sections(mesh_root['nodes/coords'])
        _check_coverage(sections, 1, node_count, '/meshes/1/nodes/coords')
        coords = np.empty((node_count, 3), dtype=np.float64)
        dtype = None
        for lo, hi, section in sections:
            chunk = np.asarray(section[...], dtype=np.float64)
            if chunk.shape != (hi - lo + 1, 3):
                raise ValueError(f'/meshes/1/nodes/coords/{section.name}: unexpected shape {chunk.shape}')
            coords[lo - 1:hi] = chunk
            dtype = dtype or str(section.dtype)
    return coords, {'path': '/meshes/1/nodes/coords', 'node_count': node_count,
                    'dtype': dtype, 'sections': [[lo, hi] for lo, hi, _ in sections]}


def _write_native_intermediate(run: Path, arrays: dict, count: int) -> dict:
    import numpy as np

    path = Path(run) / INTERMEDIATE
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = np.lib.format.open_memmap(str(path), mode='w+', dtype=np.float64, shape=(count, 3))
    for column, name in enumerate(COMPONENTS):
        handle[:, column] = arrays[name]  # sourced from HDF5, never from VTK output
    handle.flush()
    del handle
    return {'path': INTERMEDIATE, 'sha256': _sha256(path), 'dtype': 'float64',
            'shape': [count, 3], 'component_columns': list(COMPONENTS),
            'order': 'fixed frozen zone cell id ascending (direct HDF5 section order)',
            'source': 'direct h5py read of result velocity sections; not VTK output'}


def check_native_report(report: dict) -> dict:
    """Parse-only consistency check; usable without h5py/VTK/PyVista."""
    problems = []
    if not isinstance(report, dict):
        return {'ok': False, 'problems': ['report is not an object']}
    components = report.get('components')
    if not isinstance(components, dict) or set(components) != set(COMPONENTS):
        problems.append('components must contain exactly SV_U, SV_V, SV_W')
    else:
        for name, row in components.items():
            if not isinstance(row, dict) or row.get('component') != name:
                problems.append(f'{name}: component record mismatch')
            if row.get('count') != row.get('finite_count', 0) + row.get('non_finite_count', 0):
                problems.append(f'{name}: count/finite accounting mismatch')
    coordinate = report.get('coordinate_order')
    if not isinstance(coordinate, dict) or not isinstance(coordinate.get('verified_elementwise'), bool):
        problems.append('coordinate_order must record elementwise verification')
    expected = (isinstance(components, dict) and all(
        isinstance(row, dict) and row.get('verdict') == 'CONSISTENT' for row in components.values()))
    expected = bool(expected and isinstance(coordinate, dict) and coordinate.get('verdict') == 'CONSISTENT'
                    and all(report.get('checks', {}).get(key) is True
                            for key in report.get('checks', {})))
    if report.get('qualified') is not expected:
        problems.append('qualified does not match recorded checks')
    return {'ok': not problems, 'problems': problems}


def inspect_native(run: Path) -> dict:
    """Full same-scope VTK-vs-HDF5 proof; writes the native JSON and DPF .npy."""
    run = Path(run).resolve()
    report: dict = {'qualified': False, 'components': {}, 'coordinate_order': {},
                    'checked_utc': now(), 'error': None}
    try:
        contract = load_contract(run)
        scope, tol = contract['scope'], contract['tolerance']
        paths = input_paths(run)
        case, data = paths['case'], paths['data']
        hashes = _check_manifest_hashes(run)
        if not all(row['match'] for row in hashes):
            raise ValueError('velocity input hashes do not match the frozen manifest')
        mesh, reader_meta = read_volume(run)

        arrays, hdf5_fields = _read_hdf5_velocity(data, scope)
        nodes, hdf5_nodes = _read_hdf5_nodes(case)

        components = {name: _compare_arrays(mesh.cell_data[name], arrays[name], tol, name)
                      for name in COMPONENTS}
        for name in COMPONENTS:
            components[name]['observed_route'] = 'host-vtk-cff cell array'
            components[name]['reference_route'] = hdf5_fields[name]['path']
        coordinate = _compare_coordinates(mesh.points, nodes, tol['coordinates_atol_m'])
        coordinate.update({'source': hdf5_nodes, 'observed_source': 'vtkUnstructuredGrid.points',
                           'units': LENGTH_UNITS})
        intermediate = _write_native_intermediate(run, arrays, mesh.n_cells)
        intermediate.update(cell_id_first=scope['cell_id_first'], cell_id_last=scope['cell_id_last'])

        checks = {
            'input_hashes_match_manifest': all(row['match'] for row in hashes),
            'reader_enabled_velocity_only': tuple(reader_meta['enabled_arrays']) == COMPONENTS,
            'reader_single_volume_block': reader_meta['block_count'] == 1,
            'reader_cell_count_matches_zone': reader_meta['cell_count'] ==
                                              scope['cell_id_last'] - scope['cell_id_first'] + 1,
            'reader_arrays_double_scalar': all(
                row['dtype'] == 'float64' and row['number_of_components'] == 1
                for row in reader_meta['cell_data_arrays'].values()),
            'velocity_components_consistent': all(row['verdict'] == 'CONSISTENT'
                                                  for row in components.values()),
            'coordinates_consistent': coordinate['verdict'] == 'CONSISTENT',
        }
        report.update(
            verdict='CONSISTENT' if all(checks.values()) else 'FAIL',
            reason='full same-scope VTK/HDF5 proof passed' if all(checks.values())
                   else 'one or more native same-scope checks failed',
            components=components, coordinate_order=coordinate, checks=checks,
            reader=reader_meta,
            contract={'scope': dict(scope), 'velocity_tolerance': dict(tol)},
            inputs={'paths': {role: str(path) for role, path in
                              (('case', case), ('data', data))}, 'hash_checks': hashes},
            intermediate=intermediate,
        )
        report['qualified'] = bool(all(checks.values()))
        report['schema_check'] = check_native_report(report)
    except Exception as exc:  # noqa: BLE001 - a real receipt must survive a failed read
        report['qualified'] = False
        report['verdict'] = 'BLOCKED'
        report['reason'] = 'native proof did not complete'
        report['error'] = {'type': type(exc).__name__, 'message': str(exc), 'traceback': traceback.format_exc()}
    save(Path(run) / NATIVE_REPORT, report)
    return report


# ------------------------------------------------------------------- DPF route

def _dpf_labels(fields_container, index: int) -> dict:
    return {str(key): value for key, value in dict(fields_container.get_label_space(index)).items()}


def _selected_dpf_label(labels: dict, zone_id: int, time_set: int) -> bool:
    zone = labels.get('zone')
    time = labels.get('time')
    phase = labels.get('phase')
    return (zone is not None and int(zone) == zone_id
            and time is not None and int(time) == time_set
            and (phase is None or int(phase) == 1)
            and set(labels).issubset({'zone', 'time', 'phase'}))


def check_dpf_report(report: dict) -> dict:
    """Parse-only consistency check for the DPF receipt."""
    problems = []
    if not isinstance(report, dict):
        return {'ok': False, 'problems': ['report is not an object']}
    components = report.get('components')
    if not isinstance(components, dict) or set(components) != set(COMPONENTS):
        problems.append('components must contain exactly SV_U, SV_V, SV_W')
    elif not all(isinstance(row, dict) and row.get('verdict') == 'CONSISTENT'
                 for row in components.values()):
        problems.append('not every DPF velocity component is consistent')
    coordinate = report.get('coordinate_order')
    if not isinstance(coordinate, dict) or coordinate.get('verdict') != 'CONSISTENT':
        problems.append('coordinate_order (element-id mapping) is not consistent')
    if not isinstance(report.get('cleanup'), dict) or not report['cleanup'].get('ok'):
        problems.append('DPF cleanup did not complete successfully')
    if report.get('error'):
        problems.append('DPF receipt records an error')
    expected = not problems
    if report.get('qualified') is not expected:
        problems.append('qualified does not match recorded evidence')
    return {'ok': not problems, 'problems': problems}


def inspect_dpf(run: Path) -> dict:
    """DPF v242 InProcessServer proof; the native .npy is the HDF5 reference."""
    import numpy as np

    run = Path(run).resolve()
    report: dict = {'qualified': False, 'components': {}, 'coordinate_order': {},
                    'operator': RESULT_OPERATOR, 'checked_utc': now(), 'error': None,
                    'cleanup': {'ok': False, 'shutdown_called': False, 'shutdown_error': None,
                                'process_exit_releases_dlls': True}}
    checks_passed = False
    server = None
    streams = None
    data_sources = None
    started = perf_counter()
    after = {}
    try:
        native = load(run / NATIVE_REPORT)
        intermediate = native.get('intermediate') or {}
        if not intermediate.get('path'):
            raise FileNotFoundError(f'{NATIVE_REPORT} has no native intermediate reference')
        npy_path = (run / intermediate['path']).resolve()
        if not npy_path.is_file():
            raise FileNotFoundError(f'native intermediate missing: {npy_path}')
        if _sha256(npy_path) != intermediate['sha256']:
            raise ValueError('native intermediate hash mismatch; refusing to compare')

        contract = load_contract(run)
        scope, tol = contract['scope'], contract['tolerance']
        first, last = scope['cell_id_first'], scope['cell_id_last']
        count = last - first + 1
        if (intermediate.get('cell_id_first', first), intermediate.get('cell_id_last', last)) != (first, last):
            # Older intermediates recorded the interval inside shape only; verify shape instead.
            if list(intermediate.get('shape', [])) != [count, 3]:
                raise ValueError('native intermediate interval does not match frozen scope')
        reference = np.load(npy_path, mmap_mode='r', allow_pickle=False)
        if reference.shape != (count, 3) or reference.dtype != np.float64:
            raise ValueError(f'native intermediate is {reference.shape} {reference.dtype}, expected ({count}, 3) float64')

        paths = input_paths(run)
        case, data = paths['case'], paths['data']
        before = {role: _stat(path) for role, path in (('case', case), ('data', data))}
        report['inputs'] = {'paths': {role: str(path) for role, path in (('case', case), ('data', data))},
                            'before': before}

        ansys = os.environ.get('AWP_ROOT242', '').strip().strip('"')
        if not ansys or not Path(ansys).is_dir():
            raise RuntimeError('AWP_ROOT242 does not point at an installed Ansys v242 tree')
        from ansys.dpf import core

        server = core.start_local_server(ansys_path=ansys,
                                         config=core.AvailableServerConfigs.InProcessServer)
        report['server'] = {'type': type(server).__name__, 'version': str(server.version),
                            'mode': 'InProcessServer', 'ansys_path': ansys,
                            'packages': {name: _package_version(name) for name in
                                         ('ansys-dpf-core', 'ansys-dpf-post', 'numpy')}}
        data_sources = core.DataSources()
        data_sources.set_result_file_path(str(case), 'cas')
        data_sources.add_file_path(str(data), 'dat')
        streams = core.operators.metadata.streams_provider(data_sources=data_sources)

        result_info = core.operators.metadata.result_info_provider(streams_container=streams).eval()
        available = [str(item.name) for item in result_info.available_results]
        if 'velocity' not in available:
            raise RuntimeError(f'result.velocity is not exposed by this reader: {available}')
        mesh_info = core.operators.metadata.mesh_info_provider(streams_container=streams).eval()
        cell_zones = {str(key): str(value) for key, value in mesh_info.cell_zones.items()}
        if cell_zones.get(str(scope['zone_id'])) != scope['zone_name']:
            raise RuntimeError(f'zone {scope["zone_id"]} is not {scope["zone_name"]!r} in DPF: {cell_zones}')
        time_freq = core.operators.metadata.time_freq_provider(streams_container=streams).eval()
        n_sets = int(time_freq.n_sets)
        if n_sets != 1:
            raise RuntimeError(f'expected one static time set, DPF reports {n_sets}')
        report['metadata'] = {'available_results': available,
                              'unit_system_name': str(result_info.unit_system_name),
                              'cell_zones': cell_zones, 'n_sets': n_sets,
                              'analysis_type': str(result_info.analysis_type),
                              'solver_version': str(result_info.solver_version)}
        if not str(result_info.unit_system_name).startswith('SI:'):
            raise RuntimeError(f'DPF unit system is not SI: {result_info.unit_system_name}')

        zone_scoping = core.Scoping(ids=[scope['zone_id']], location=core.locations.zone)
        meshes = core.operators.mesh.meshes_provider(
            streams_container=streams, region_scoping=zone_scoping, time_scoping=[1]).eval()
        fields = core.operators.result.velocity(
            streams_container=streams, time_scoping=[1],
            region_scoping=zone_scoping, mesh=meshes).eval()

        label_pairs = [(index, _dpf_labels(fields, index)) for index in range(len(fields))]
        selected = [(index, labels) for index, labels in label_pairs
                    if _selected_dpf_label(labels, scope['zone_id'], 1)]
        if not selected:
            raise RuntimeError(f'no DPF field for zone={scope["zone_id"]}, time=1, phase=1: {label_pairs}')
        distinct = {tuple(sorted(labels.items())) for _, labels in selected}
        if len(distinct) != 1:
            raise RuntimeError(f'DPF field selection is not a single preset label: {label_pairs}')

        id_parts = []
        value_parts = []
        locations = set()
        units = set()
        for index, labels in selected:
            field = fields[index]
            locations.add(str(field.location))
            units.add(str(field.unit))
            values = np.asarray(field.data, dtype=np.float64)
            if values.ndim == 1:
                values = values.reshape(-1, 1)
            if values.shape[1] != 3:
                raise RuntimeError(f'DPF velocity is not a native 3-component field: {values.shape}')
            ids = np.asarray(field.scoping.ids, dtype=np.int64)
            if ids.size != values.shape[0] or str(field.scoping.location).lower() not in {'elemental', 'element'}:
                raise RuntimeError(f'DPF elemental scoping mismatch: ids={ids.size}, rows={values.shape[0]}, '
                                   f'location={field.scoping.location}')
            id_parts.append(ids)
            value_parts.append(values)
        location = next(iter(locations))
        unit = next(iter(units))
        if len(locations) != 1 or location.lower() != 'elemental':
            raise RuntimeError(f'expected native Elemental location, got {locations}')
        if len(units) != 1 or not _unit_ok(unit, VELOCITY_UNITS):
            raise RuntimeError(f'expected {VELOCITY_UNITS}, got {units}')

        dpf_ids = id_parts[0] if len(id_parts) == 1 else np.concatenate(id_parts)
        dpf_values = value_parts[0] if len(value_parts) == 1 else np.concatenate(value_parts, axis=0)
        if dpf_ids.size != count:
            raise RuntimeError(f'DPF element count {dpf_ids.size} != frozen zone size {count}')
        positions = dpf_ids - first
        if bool(np.any(positions < 0)) or bool(np.any(positions >= count)):
            raise RuntimeError('DPF element ids fall outside the frozen zone interval')
        if int(np.unique(positions).size) != count:
            raise RuntimeError('DPF element ids are not a unique one-to-one zone covering')

        components = {}
        for column, name in enumerate(COMPONENTS):
            row = _compare_arrays(dpf_values[:, column], reference[positions, column], tol, name)
            row.update(observed_route='DPF result.velocity (Elemental)',
                       reference_route=f'native HDF5 .npy column {column}',
                       dpf_component=column, zone_id=scope['zone_id'], time_set=1)
            components[name] = row
        coordinate = {
            'verdict': 'CONSISTENT' if all(row['verdict'] == 'CONSISTENT'
                                          for row in components.values()) else 'FAIL',
            'mapping': 'DPF elemental scoping id -> (id - cell_id_first) row of native HDF5 .npy',
            'verified_elementwise': True, 'element_count': int(dpf_ids.size),
            'first_element_id': int(dpf_ids.min()), 'last_element_id': int(dpf_ids.max()),
            'unique_element_ids': True, 'zone_id': scope['zone_id'], 'time_set': 1,
            'phase_label_verified': selected[0][1].get('phase') is not None,
            'phase_basis': 'explicit phase 1 if labelled; otherwise native CFF has only phase-1',
        }
        checks = {
            'native_intermediate_hash': True,
            'single_time_set': n_sets == 1,
            'zone_explicit': cell_zones.get(str(scope['zone_id'])) == scope['zone_name'],
            'single_preset_label': len(distinct) == 1,
            'native_elemental_location': location.lower() == 'elemental',
            'native_velocity_units': _unit_ok(unit, VELOCITY_UNITS),
            'operator_is_velocity_not_magnitude': RESULT_OPERATOR == 'result.velocity'
                                                   and dpf_values.shape[1] == 3,
            'element_ids_one_to_one': coordinate['unique_element_ids'],
            'velocity_components_consistent': all(row['verdict'] == 'CONSISTENT'
                                                  for row in components.values()),
        }
        report.update(
            operator=RESULT_OPERATOR, field_labels=selected[0][1],
            selected_field_count=len(selected), selected_labels=list(sorted(distinct, key=repr)[0]),
            location=location, unit=unit, components=components, coordinate_order=coordinate,
            checks=checks, timing_s={'total': perf_counter() - started},
        )
        checks_passed = all(checks.values())
    except ImportError as exc:
        report['error'] = {'type': 'ImportError', 'message': str(exc),
                           'note': 'DPF entry must run under .venv-dpf; PyVista/h5py are not imported here',
                           'traceback': traceback.format_exc()}
    except Exception as exc:  # noqa: BLE001 - always leave a real receipt
        report['error'] = {'type': type(exc).__name__, 'message': str(exc),
                           'traceback': traceback.format_exc()}
    finally:
        cleanup = report['cleanup']
        streams = None
        data_sources = None
        try:
            if server is not None:
                server.shutdown()
                cleanup['shutdown_called'] = True
        except Exception:  # noqa: BLE001
            cleanup['shutdown_error'] = traceback.format_exc()
        cleanup['ok'] = bool(cleanup['shutdown_called'] and not cleanup['shutdown_error']
                             and server is not None)
        try:
            after = {role: _stat(path) for role, path in input_paths(run).items()}
            report.setdefault('inputs', {})['after'] = after
            before = report.get('inputs', {}).get('before')
            report['inputs_unchanged'] = (all(before[role] == after[role] for role in ('case', 'data'))
                                          if isinstance(before, dict) and len(before) == 2 else None)
        except Exception:  # noqa: BLE001
            report['inputs_unchanged'] = None
            report['inputs_check_error'] = traceback.format_exc()
        report['qualified'] = bool(checks_passed and cleanup['ok']
                                   and report['inputs_unchanged'] is True and not report.get('error'))
        report['timing_s'] = {**report.get('timing_s', {}), 'total': perf_counter() - started}
        save(run / DPF_REPORT, report)
    return report


def _package_version(name: str):
    try:
        import importlib.metadata
        return importlib.metadata.version(name)
    except Exception:  # noqa: BLE001
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('route', choices=('native', 'dpf'))
    parser.add_argument('run', type=Path)
    args = parser.parse_args()
    run = args.run.resolve()
    report = inspect_native(run) if args.route == 'native' else inspect_dpf(run)
    print(json.dumps({'route': args.route, 'qualified': report.get('qualified'),
                      'reason': report.get('reason') or (report.get('error') or {}).get('message'),
                      'report': str(run / (NATIVE_REPORT if args.route == 'native' else DPF_REPORT))},
                     ensure_ascii=False), flush=True)
    return 0 if report.get('qualified') else 1


if __name__ == '__main__':
    raise SystemExit(main())

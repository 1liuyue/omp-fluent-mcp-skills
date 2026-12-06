"""Native cell-pressure slice and explicit cell-to-point pressure isosurface."""
from __future__ import annotations

import argparse
from pathlib import Path
from time import perf_counter

from probe_cff_pressure import load, save


def pressure_slice(mesh, origin, normal):
    """Intersect volume cells; copy their pressure onto cut polygons, no smoothing."""
    return mesh.slice(normal=normal, origin=origin, generate_triangles=False)


def pressure_isosurface(mesh, pressure_pa):
    """Interpolate adjacent-cell mean pressures as nodal data for linear contouring."""
    nodal = mesh.cell_data_to_point_data(pass_cell_data=False)
    return nodal.contour([pressure_pa], scalars='SV_P', preference='point')


def max_plane_residual(points, origin, normal) -> float:
    import numpy as np

    unit = np.asarray(normal, dtype=float)
    return float(abs((points - origin) @ (unit / np.linalg.norm(unit))).max())


def analytic_checks() -> dict:
    import numpy as np
    import pyvista as pv

    grid = pv.ImageData(dimensions=(4, 4, 4)).cast_to_unstructured_grid()
    x, y, z = grid.points.T
    grid.point_data['linear'] = 3 * x - 2 * y + z
    grid.cell_data['SV_P'] = grid.cell_centers().points[:, 0].astype(float)
    cut = pressure_slice(grid, (1.25, 0, 0), (1, 0, 0))
    cx, cy, cz = cut.points.T
    cut_data = {
        'count': cut.n_cells, 'bounds_m': list(cut.bounds),
        'max_geometric_error_m': max_plane_residual(cut.points, (1.25, 0, 0), (1, 0, 0)),
        'max_linear_field_error': float(abs(cut.point_data['linear'] - (3 * 1.25 - 2 * cy + cz)).max()),
        'native_cell_values_pa': np.unique(cut.cell_data['SV_P']).tolist(),
    }
    iso = pressure_isosurface(grid, 1.25)
    iso_data = {
        'count': iso.n_cells, 'bounds_m': list(iso.bounds),
        'max_independent_affine_residual_pa': float(abs(iso.points[:, 0] - 1.25).max()),
        'outside_range_polygon_count': pressure_isosurface(grid, 9).n_cells,
    }
    tolerance = 1e-6
    cut_data['ok'] = (cut_data['count'] == 9 and np.allclose(cut.bounds, (1.25, 1.25, 0, 3, 0, 3), rtol=0, atol=tolerance)
                      and cut_data['max_geometric_error_m'] <= tolerance and cut_data['max_linear_field_error'] <= tolerance
                      and cut_data['native_cell_values_pa'] == [1.5])
    iso_data['ok'] = (iso_data['count'] > 0 and iso_data['max_independent_affine_residual_pa'] <= tolerance
                      and np.allclose(iso.bounds, (1.25, 1.25, 0, 3, 0, 3), rtol=0, atol=tolerance)
                      and iso_data['outside_range_polygon_count'] == 0)
    return {'grid': '3x3x3 unit hexes, cell-centre p=x and point scalar 3x-2y+z', 'tolerance': tolerance,
            'slice': cut_data, 'isosurface': iso_data}


def cff_bounds(case: str) -> list[float]:
    import h5py
    import numpy as np

    with h5py.File(case, 'r') as cas:
        group = cas['meshes/1/nodes/coords']
        low = np.full(3, np.inf)
        high = np.full(3, -np.inf)
        for section in group.values():
            if section.ndim != 2 or section.shape[1] != 3:
                raise ValueError('unrecognised CFF coordinate association')
            for start in range(0, len(section), 262144):
                coords = section[start:start + 262144]
                low = np.minimum(low, coords.min(axis=0))
                high = np.maximum(high, coords.max(axis=0))
        return np.column_stack((low, high)).ravel().tolist()


def execute(run: Path) -> None:
    import numpy as np
    import pyvista as pv
    from vtkmodules.vtkIOFLUENTCFF import vtkFLUENTCFFReader

    contract = load(run / 'run.json')
    plan = load(run / 'derived/geometry-plan.json')
    static = load(run / 'derived/pressure-comparison.json')
    if static['verdict'] != 'CONSISTENT':
        raise RuntimeError('real geometry requires a qualified native pressure scope')
    clean = analytic_checks()
    save(run / 'derived/analytic-geometry.json', clean)
    inputs = {row['role']: row for row in contract['inputs']}
    case = inputs['case']['path']
    bounds = cff_bounds(case)
    start = perf_counter()
    reader = vtkFLUENTCFFReader()
    errors = []
    reader.AddObserver('ErrorEvent', lambda *_: errors.append('VTK reader error'))
    reader.SetFileName(case)
    reader.UpdateInformation()
    reader.DisableAllCellArrays()
    reader.SetCellArrayStatus('SV_P', 1)
    reader.Update()
    parts = reader.GetOutput()
    if errors or parts.GetNumberOfBlocks() != 1:
        raise RuntimeError(f'volume read failed: {errors}, blocks={parts.GetNumberOfBlocks()}')
    mesh = pv.wrap(parts.GetBlock(0))
    expected = static['definition']['required_count']
    if mesh.n_cells != expected or set(mesh.cell_data.keys()) != {'SV_P'}:
        raise RuntimeError('pressure volume no longer matches the Phase 0 count or array selection')
    elapsed = perf_counter() - start
    xyz_error = float(max(abs(np.asarray(mesh.bounds) - bounds)))
    if xyz_error > plan['geometry_atol_m']:
        raise RuntimeError(f'coordinates differ against the stored CFF node bounds: {xyz_error} m')
    cut = pressure_slice(mesh, plan['slice']['origin_m'], plan['slice']['normal'])
    target = plan['isosurface']['pressure_pa']
    iso = pressure_isosurface(mesh, target)
    cut_values = cut.cell_data.get('SV_P', np.array([]))
    iso_values = iso.point_data.get('SV_P', np.array([]))
    cut_error = max_plane_residual(cut.points, plan['slice']['origin_m'], plan['slice']['normal']) if cut.n_points else None
    iso_error = float(abs(iso_values - target).max()) if len(iso_values) else None
    cut_ok = bool(clean['slice']['ok'] and cut.n_cells > 0 and len(cut_values) == cut.n_cells
                  and np.isfinite(cut_values).all() and cut_error <= plan['geometry_atol_m'])
    iso_ok = bool(clean['isosurface']['ok'] and iso.n_cells > 0 and len(iso_values) == iso.n_points
                  and np.isfinite(iso_values).all() and iso_error <= plan['pressure_atol_pa'])
    results = {
        'route': 'host-vtk-cff', 'zone': static['definition']['zone'], 'units': {'length': 'm', 'pressure': 'Pa'},
        'load_s': elapsed, 'operators_s': perf_counter() - start - elapsed, 'field': 'SV_P', 'time_set': 1,
        'enabled_arrays': ['SV_P'], 'vtk_bounds_m': list(mesh.bounds), 'direct_cff_bounds_m': bounds,
        'max_bounds_delta_m': xyz_error, 'plane': {**plan['slice'], 'cells': cut.n_cells, 'points': cut.n_points,
            'bounds_m': list(cut.bounds) if cut.n_points else None, 'max_plane_residual_m': cut_error,
            'association': 'source cell scalar copied to each slice polygon', 'qualified': cut_ok},
        'isosurface': {**plan['isosurface'], 'cells': iso.n_cells, 'points': iso.n_points,
            'bounds_m': list(iso.bounds) if iso.n_points else None, 'max_interpolated_residual_pa': iso_error,
            'association': 'adjacent volume cells averaged to nodes then VTK linear interpolation', 'qualified': iso_ok},
        'uncovered': ['other CFF pairs and versions', 'non-pressure fields', 'transients', 'additional phases and volume zones'],
    }
    save(run / 'derived/real-geometry.json', results)
    if iso_ok:
        iso.save(run / 'derived/stack-isopressure.vtp')
    if cut_ok:
        base = run / 'extract-vtk'
        base.mkdir()
        scene = {'name': 'stack-pressure-slice', 'kind': 'contour', 'field': 'SV_P', 'units': 'Pa',
                 'surfaces': ['stack:oblique-slice'], 'view': 'isometric', 'title': 'Stack | oblique slice at y = 30 m',
                 'bar_title': 'Gauge static pressure [Pa]', 'size': [1150, 950], 'time_or_set': '1',
                 'distribution': {'endpoint_fraction': .02, 'near_endpoint_warn_fraction': .25}}
        values = [float(cut_values.min()), float(cut_values.max())]
        np.savez_compressed(base / 'slice.npz', vertices=cut.points, connectivity=cut.faces, values=cut_values)
        save(base / 'manifest.json', {'schema_version': 1, 'stage': 'extract', 'route': 'host-vtk-cff',
             'case': inputs['case'], 'data': inputs['data'], 'scenes': [{'scene': scene, 'range': values, 'range_source': 'auto',
                 'surfaces': [{'surface': scene['surfaces'][0], 'npz': 'slice.npz', 'field': 'SV_P', 'association': 'cell',
                               'value_count': len(cut_values), 'finite': len(cut_values),
                               'min': values[0], 'max': values[1]}]}]})
    if not cut_ok or not iso_ok:
        raise RuntimeError('unqualified geometry capability recorded; partial evidence retained')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    execute(parser.parse_args().run.resolve())

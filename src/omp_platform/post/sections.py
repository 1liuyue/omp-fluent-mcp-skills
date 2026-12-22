"""Cell-constant CFF sampling. No approximate centroids or invented missing values."""
import h5py
import numpy as np

from .cff_pair import read_cell_field
from .cff_reader import read_cff_face_field_merged
from .connectivity import connectivity, volume_grid, zone_ranges


def geometry(case):
    with h5py.File(case, 'r') as handle:
        return connectivity(handle['meshes/1'])


def cell_grid(case, data):
    points, faces, zones, cells = geometry(case)
    del faces, zones
    dim = points.shape[1]
    grid = volume_grid(points, cells)
    del cells
    with h5py.File(data, 'r') as handle:
        g = handle['results/1/phase-1/cells']
        velocity = np.column_stack([read_cell_field(g['SV_'+k]) for k in 'UVW'[:dim]])
        grid.cell_data['velocity'] = velocity
        grid.cell_data['speed'] = np.linalg.norm(velocity, axis=1)
        grid.cell_data['density'] = read_cell_field(g['SV_DENSITY'])
        if 'SV_T' in g:
            grid.cell_data['temperature'] = read_cell_field(g['SV_T'])
    return grid


def probes(grid, points, field):
    ids = np.atleast_1d(grid.find_containing_cell(np.asarray(points, float)))
    if np.any(ids < 0):
        raise ValueError('Probe outside fluid')
    return grid.cell_data[field][ids]


def section(grid, origin, normal, field='speed'):
    direction = np.asarray(normal, dtype=float)
    length = np.linalg.norm(direction)
    if not np.isfinite(length) or not length:
        raise ValueError('Invalid plane normal')
    direction = direction/length
    cut = grid.slice(normal=direction, origin=origin).triangulate()
    if not cut.n_cells:
        raise ValueError('Plane misses fluid')
    areas = cut.compute_cell_sizes()['Area']
    values = cut.cell_data[field]
    flow = (cut.cell_data['velocity'] @ direction) * cut.cell_data['density'] * areas
    if not np.isfinite([areas, values, flow]).all() or areas.sum() <= 0:
        raise ValueError('Invalid cut data')
    net = flow.sum()
    return cut, dict(area_m2=float(areas.sum()), area_mean=float(np.average(values, weights=areas)),
                     forward_kg_s=float(flow[flow>0].sum()), reverse_kg_s=float(-flow[flow<0].sum()),
                     mass_mean=float(values @ flow/net) if abs(net) > 1e-12*abs(flow).sum() else None,
                     origin_m=list(map(float, origin)), normal=direction.tolist(), interpolation='cell_constant')


def port_flux_check(case, data, ports):
    with h5py.File(case, 'r') as handle:
        zones = zone_ranges(handle['meshes/1'])
    flux = read_cff_face_field_merged(data)['values']
    result = {}
    for zone, sample in ports.items():
        if 'mass_flow_kg_s' not in sample:
            continue
        span, interior = zones[zone]
        if interior:
            raise ValueError('Expected an external boundary')
        faces = -flux[span]  # CFF outward positive; report definitions inward positive.
        if len(faces) != span.stop-span.start or not np.isfinite(faces).all():
            raise ValueError(f'Missing face coverage: {zone}')
        result[zone] = dict(incoming_kg_s=float(faces[faces>0].sum()), outgoing_kg_s=float(-faces[faces<0].sum()),
                            net_kg_s=float(faces.sum()), matches=bool(np.isclose(faces.sum(), sample['mass_flow_kg_s'], rtol=1e-6, atol=1e-12)))
    return result

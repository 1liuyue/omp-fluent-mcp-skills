"""Cell-constant CFF sampling. No approximate centroids or invented missing values."""
import math

import h5py
import numpy as np

from .cff_pair import read_cell_field
from .cff_reader import read_cff_face_field_merged
from .connectivity import connectivity, face_topology, volume_grid, zone_ranges


def geometry(case, *, adjacent=None):
    with h5py.File(case, 'r') as handle:
        return connectivity(handle['meshes/1'], adjacent=adjacent)


def cell_grid(case, data, *, adjacent=None):
    points, faces, zones, cells = geometry(case, adjacent=adjacent)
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


def probes(grid, points, field, *, with_clearance=False):
    xyz = np.atleast_2d(np.asarray(points, dtype=float))
    if xyz.ndim != 2 or xyz.shape[1] != 3 or not len(xyz) or not np.isfinite(xyz).all():
        raise ValueError('Invalid probe coordinates')
    if hasattr(grid, "cell_connectivity") or with_clearance:
        from .point_location import containing_cells
        ids, distances = containing_cells(grid, xyz)
    else:
        ids = np.atleast_1d(grid.find_containing_cell(xyz))
    if (ids.shape != (len(xyz),) or ids.dtype.kind not in 'iu' or np.any(ids < 0)
            or np.any(ids >= grid.n_cells)):
        raise ValueError('Probe outside fluid')
    values = grid.cell_data[field][ids]
    if not np.isfinite(values).all():
        raise ValueError('Invalid probe field')
    return (ids, values, distances) if with_clearance else values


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
    velocity = np.asarray(cut.cell_data['velocity'], dtype=float)
    direction_used = direction[:velocity.shape[1]] if velocity.ndim == 2 and velocity.shape[1] == 2 else direction
    flow = (velocity @ direction_used) * cut.cell_data['density'] * areas
    if not np.isfinite([areas, values, flow]).all() or areas.sum() <= 0:
        raise ValueError('Invalid cut data')
    net = flow.sum()
    return cut, dict(area_m2=float(areas.sum()), area_mean=float(np.average(values, weights=areas)),
                     forward_kg_s=float(flow[flow>0].sum()), reverse_kg_s=float(-flow[flow<0].sum()),
                     mass_mean=float(values @ flow/net) if abs(net) > 1e-12*abs(flow).sum() else None,
                     origin_m=list(map(float, origin)), normal=direction.tolist(), interpolation='cell_constant')


def check_closed_sections(case, data, spec, *, integral_scale=1.0):
    """Check closed fluid-loop section mass conservation from CFF fields and geometry.

    2D uses exact interior-face SV_FLUX across a grid-aligned section plane; an
    arbitrary cut uses cell-constant velocity polygon clipping. 3D uses the
    existing surface slice. No inlet denominator is ever used.
    """
    cuts = spec.get('closed_sections')
    if not isinstance(cuts, list) or not cuts:
        raise ValueError('closed_sections_missing')
    abs_tol = float(spec['tolerances']['closed_section_abs_tol_kg_s'])
    rel_tol_raw = spec['tolerances'].get('closed_section_rel_tol')
    rel_tol = float(rel_tol_raw) if rel_tol_raw is not None else None
    rel_tol_source = 'frozen_spec' if rel_tol is not None else 'legacy_abs_kg_s_only'
    dim = spec['source']['dimension']
    results = []
    if dim == 2:
        with h5py.File(case, 'r') as handle:
            points, faces, zones, owners, others = face_topology(handle['meshes/1'])
        flux = read_cff_face_field_merged(data, 'SV_FLUX')
        values = flux['values']
        grid = cell_grid(case, data)
        centers = np.asarray(grid.cell_centers().points, dtype=float)
        if len(values) != len(owners) or not np.isfinite(values).all():
            raise ValueError('incomplete_closed_flux_field')
        for item in cuts:
            axis = item['axis']
            origin = list(item['origin_m'])
            if len(origin) != 2:
                raise ValueError('closed_section_origin_dimension_mismatch:' + item['name'])
            # In 2D origin_m[axis] is the plane coordinate; the other component is ignored.
            cut = float(origin[axis])
            signed = []
            aligned = False
            for index, ring in enumerate(faces):
                c0, c1 = int(owners[index]), int(others[index])
                if c1 < 0:
                    continue
                face_center = points[ring].mean(axis=0)
                if abs(face_center[axis] - cut) < 1e-9 and (centers[c0, axis] - cut) * (centers[c1, axis] - cut) < 0:
                    aligned = True
                    sign = 1.0 if centers[c0, axis] < cut else -1.0
                    signed.append(float(values[index]) * sign)
            if not aligned:
                # Arbitrary cut through cell interiors: integrate cell-constant rho*u_n over polygon chords.
                velocity = np.asarray(grid.cell_data['velocity'], float)
                density = np.asarray(grid.cell_data['density'], float)
                for cell in range(grid.n_cells):
                    poly = np.asarray(grid.get_cell(cell).points, float)[:, :2]
                    pmin, pmax = poly[:, axis].min(), poly[:, axis].max()
                    if not (pmin < cut < pmax):
                        continue
                    chord = []
                    for a, b in zip(poly, np.roll(poly, -1, axis=0)):
                        da, db = a[axis] - cut, b[axis] - cut
                        if (da < 0 < db) or (db < 0 < da):
                            chord.append(a + (b - a) * (da / (da - db)))
                    if len(chord) >= 2:
                        length = float(np.linalg.norm(chord[0] - chord[1]))
                        signed.append(float(density[cell] * velocity[cell, axis] * length))
            signed = np.asarray(signed, float) * integral_scale
            forward = float(signed[signed > 0].sum())
            reverse = float(-signed[signed < 0].sum())
            scale = max(forward, reverse)
            if scale <= 0 or not math.isfinite(scale):
                raise ValueError('closed_section_no_flow:' + item['name'])
            net = forward - reverse
            abs_error_kg_s = abs(net)
            rel_error = abs_error_kg_s / scale
            section_ok = (rel_error <= rel_tol) if rel_tol is not None else (abs_error_kg_s <= abs_tol)
            results.append(dict(name=item['name'], forward_kg_s=forward, reverse_kg_s=reverse, net_kg_s=net,
                                throughflow_kg_s=scale, forward_reverse_ratio=forward / scale,
                                reverse_forward_ratio=reverse / scale, error=rel_error, abs_error_kg_s=abs_error_kg_s,
                                rel_tolerance=rel_tol, abs_tolerance_kg_s=abs_tol,
                                tolerance=rel_tol if rel_tol is not None else abs_tol,
                                tolerance_source=rel_tol_source, ok=section_ok))
        with h5py.File(case, 'r') as handle:
            zones = zone_ranges(handle['meshes/1'])
        outer = math.fsum(float(values[i]) for _, (span, interior) in zones.items()
                          if not interior for i in range(span.start, span.stop)) * integral_scale
    else:
        grid = cell_grid(case, data)
        for item in cuts:
            normal = np.zeros(3)
            normal[item['axis']] = 1.0
            origin = list(item['origin_m'])
            if len(origin) != 3:
                raise ValueError('closed_section_origin_dimension_mismatch:' + item['name'])
            _, reading = section(grid, origin, normal)
            forward, reverse = reading['forward_kg_s'], reading['reverse_kg_s']
            scale = max(forward, reverse) * integral_scale
            if scale <= 0 or not math.isfinite(scale):
                raise ValueError('closed_section_no_flow:' + item['name'])
            net_scaled = (forward - reverse) * integral_scale
            abs_error_kg_s = abs(net_scaled)
            rel_error = abs_error_kg_s / scale
            section_ok = (rel_error <= rel_tol) if rel_tol is not None else (abs_error_kg_s <= abs_tol)
            results.append(dict(name=item['name'], area_m2=reading['area_m2'] * integral_scale,
                                forward_kg_s=forward * integral_scale, reverse_kg_s=reverse * integral_scale,
                                net_kg_s=net_scaled, throughflow_kg_s=scale,
                                forward_reverse_ratio=forward / (scale / integral_scale),
                                reverse_forward_ratio=reverse / (scale / integral_scale),
                                error=rel_error, abs_error_kg_s=abs_error_kg_s,
                                rel_tolerance=rel_tol, abs_tolerance_kg_s=abs_tol,
                                tolerance=rel_tol if rel_tol is not None else abs_tol,
                                tolerance_source=rel_tol_source, ok=section_ok))
        with h5py.File(case, 'r') as handle:
            zones = zone_ranges(handle['meshes/1'])
        flux = read_cff_face_field_merged(data, 'SV_FLUX')['values']
        outer = math.fsum(float(flux[i]) for _, (span, interior) in zones.items()
                          if not interior for i in range(span.start, span.stop)) * integral_scale
    outer_ok = abs(outer) <= abs_tol
    ok = all(row['ok'] for row in results) and outer_ok
    if not ok:
        raise ValueError('closed_section_imbalance')
    return dict(sections=results, outer_boundary_net_kg_s=outer,
                abs_tolerance_kg_s=abs_tol, rel_tolerance=rel_tol,
                tolerance=abs_tol, tolerance_source=rel_tol_source, ok=True,
                basis='signed_face_SV_FLUX_or_cell_chord_and_outer_zero')


def port_flux_check(case, data, ports, *, integral_scale=1.):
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
        faces = -flux[span] * integral_scale  # CFF outward positive; report definitions inward positive.
        if len(faces) != span.stop-span.start or not np.isfinite(faces).all():
            raise ValueError(f'Missing face coverage: {zone}')
        native = sample['mass_flow_kg_s']
        if not np.isfinite(native):
            raise ValueError(f'Invalid native flux: {zone}')
        net = float(faces.sum())
        result[zone] = dict(face_count=len(faces), integral_scale=integral_scale,
                            native_kg_s=native, difference_kg_s=net-native,
                            tolerance_kg_s=1e-12+1e-6*abs(native),
                            direction='inward_positive', phase='phase-1',
                            incoming_kg_s=float(faces[faces>0].sum()), outgoing_kg_s=float(-faces[faces<0].sum()),
                            net_kg_s=float(faces.sum()), matches=bool(np.isclose(faces.sum(), sample['mass_flow_kg_s'], rtol=1e-6, atol=1e-12)))
    return result


def closed_farfield_roundoff(case, data, spec, ports, fluxes):
    """Independent check for near cancellation. Never replace the strict net comparison."""
    physics = spec.get('physics', {})
    if (len(ports) != 1 or spec.get('schema_version') != 4 or physics['flow'].get('time_mode') != 'steady'
            or spec['source'].get('two_dim_space') == 'axisymmetric' or physics['species']['enabled']
            or any(s.get('time_step_s') is not None for s in spec['execution']['stages'])):
        return None
    zone, = ports
    kinds = {entry['zone']: entry['kind'] for entry in spec['expanded_boundaries'].values()}
    if (kinds.get(zone) != 'pressure-far-field' or len(kinds) != len(spec['expanded_boundaries'])
            or any(kind not in {'wall', 'symmetry'} for z, kind in kinds.items() if z != zone)):
        return None
    ref = spec.get('reference_values') or {}
    factors = [ref.get(key) for key in ('density_kg_m3', 'velocity_m_s', 'area_m2')]
    limit = spec['acceptance']['relative_tolerances'].get('mass')
    stages = spec['execution']['stages']
    resolution = (stages[-1].get('monitor') or {}).get('absolute_tol_kg_s') if stages else None
    if not all(type(x) in (int, float) and math.isfinite(x) and x > 0 for x in [*factors, limit, resolution]):
        return None
    reference = math.prod(factors)
    if not math.isfinite(reference) or reference <= 0:
        return None

    with h5py.File(case, 'r') as handle:
        mesh = handle['meshes/1']
        zones = zone_ranges(mesh)
        topology = mesh['faces/zoneTopology']
        types = dict(zip(topology['name'].asstr()[0].split(';'), topology['zoneType'][:], strict=True))
    expected = {'pressure-far-field': 9, 'wall': 3, 'symmetry': 7}
    if ({z for z, (_, interior) in zones.items() if not interior} != set(kinds)
            or any(types[z] != expected[k] for z, k in kinds.items())):
        return None
    # The merged reader promotes all shards to binary64. Check the original storage first.
    with h5py.File(data, 'r') as handle:
        shards = handle['results/1/phase-1/faces/SV_FLUX']
        if not all(ds.dtype.kind == 'f' and ds.dtype.itemsize == 8 and ds.ndim == 1
                   and 'minId' in ds.attrs and 'maxId' in ds.attrs for ds in shards.values()):
            return None
    field = read_cff_face_field_merged(data)['values']
    if len(field) != max(span.stop for span, _ in zones.values()) or not np.isfinite(field).all():
        return None
    if any(np.any(field[zones[z][0]] != 0) for z in kinds if z != zone):
        return None
    faces = -field[zones[zone][0]]
    if not (np.any(faces > 0) and np.any(faces < 0)):
        return None
    net = math.fsum(faces)
    gross = math.fsum(abs(faces))
    reported = fluxes[zone]['mass_flow_kg_s']
    # One representable spacing at the absolute flux scale, independent of face count.
    # This certifies agreement to machine precision, not the solver's reduction order.
    delta = abs(net - reported)
    if (not math.isfinite(gross) or math.ulp(gross) >= min(resolution, reference * limit)
            or not (net > 0 and reported > 0 or net < 0 and reported < 0)
            or max(abs(net), abs(reported)) / reference > limit or delta > math.ulp(gross)):
        return None
    return dict(basis='machine_precision_only', zone=zone, face_count=len(faces),
                other_boundary_faces=sum(zones[z][0].stop - zones[z][0].start for z in kinds if z != zone),
                gross_kg_s=gross, fsum_kg_s=net, reported_kg_s=reported, delta_kg_s=delta,
                gross_ulp_kg_s=math.ulp(gross), cff_mass_balance_rel_err=abs(net) / reference,
                reported_mass_balance_rel_err=abs(reported) / reference)

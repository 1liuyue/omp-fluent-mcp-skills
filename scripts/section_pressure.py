"""Area-weight stored gauge pressure on named planar Fluent boundary faces."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import numpy as np

from comparison_error import comparison_error
from probe_cff_pressure import ROOT, file_record, load, save


def section_pressure(vertices, connectivity, values, *, planarity_m: float) -> tuple[dict, np.ndarray, np.ndarray]:
    """Reduce axis-aligned planar faces and return one radius and area per face."""
    vertices = np.asarray(vertices, dtype=float).reshape(-1, 3)
    connectivity = np.asarray(connectivity)
    values = np.asarray(values, dtype=float)
    if not len(vertices) or not len(values) or values.ndim != 1 or not np.isfinite(vertices).all() or not np.isfinite(values).all():
        raise ValueError('need finite coordinates and one finite pressure per face')
    if connectivity.ndim != 1 or not np.issubdtype(connectivity.dtype, np.integer):
        raise ValueError('expected flattened integer connectivity')
    if not np.isfinite(planarity_m) or planarity_m <= 0:
        raise ValueError('need positive finite planarity tolerance')
    lo, hi = vertices.min(axis=0), vertices.max(axis=0)
    axis = int(np.argmin(hi - lo))
    if hi[axis] - lo[axis] > planarity_m:
        raise ValueError(f'boundary is not planar along a coordinate axis: {hi - lo}')
    projected = np.delete(vertices - (hi + lo) / 2, axis, axis=1)
    radii = np.empty(len(values))
    areas = np.empty(len(values))
    offset = 0
    for face in range(len(values)):
        if offset >= len(connectivity):
            raise ValueError('fewer geometric faces than pressure samples')
        n = int(connectivity[offset])
        ids = connectivity[offset + 1:offset + 1 + n]
        if n < 3 or len(ids) != n or ids.min() < 0 or ids.max() >= len(vertices):
            raise ValueError(f'invalid polygon connectivity at face {face}')
        polygon = projected[ids]
        following = np.roll(polygon, -1, axis=0)
        cross = polygon[:, 0] * following[:, 1] - polygon[:, 1] * following[:, 0]
        area_twice_signed = cross.sum()
        if not np.isfinite(area_twice_signed) or area_twice_signed == 0:
            raise ValueError(f'zero or invalid geometric area at face {face}')
        areas[face] = abs(area_twice_signed) / 2
        centroid = ((polygon + following) * cross[:, None]).sum(axis=0) / (3 * area_twice_signed)
        radii[face] = np.linalg.norm(centroid)
        offset += n + 1
    if offset != len(connectivity):
        raise ValueError('more geometric faces than pressure samples')
    area = float(areas.sum())
    return ({'value_pa': float(np.dot(areas, values) / area), 'area_m2': area, 'faces': len(values),
             'normal_axis': 'xyz'[axis], 'normal_span_m': float(hi[axis] - lo[axis]),
             'bounds_m': np.column_stack((lo, hi)).tolist(), 'min_pa': float(values.min()), 'max_pa': float(values.max())}, radii, areas)


def run_operator(run: Path, op_id: str) -> Path:
    if not op_id or not all(char.isascii() and (char.isalnum() or char in '-_') for char in op_id):
        raise ValueError('op_id must use ASCII letters, digits, hyphens or underscores')
    target = run / 'derived' / 'ops' / op_id
    target.mkdir(parents=True, exist_ok=False)
    plan_file = run / 'derived/boundary-plan.json'
    manifest_path = run / 'extract-boundary/manifest.json'
    manifest = load(manifest_path)
    plan = load(plan_file)
    cff = load(run / 'raw/cff-metadata.json')
    case, data = (file_record(Path(manifest[k]['path'])) for k in ('case', 'data'))
    if any(rec['sha256'] != manifest[k]['sha256'] for k, rec in (('case', case), ('data', data))):
        raise ValueError('case/data hashes no longer match the extraction manifest')
    zones = {zone['name']: zone for zone in cff['face_zones']}
    reference = plan['reference']['gauge_pressure_pa']
    limits = plan['limits']
    sources = [file_record(plan_file), file_record(manifest_path),
               file_record(ROOT / plan['reference']['path']), file_record(ROOT / plan['reference']['transcript'])]
    results = []
    import h5py

    with h5py.File(data['path'], 'r') as f:
        pressure = f['results/1/phase-1/faces/SV_P/1']
        first, last = (int(pressure.attrs[key][0]) for key in ('minId', 'maxId'))
        for entry in manifest['scenes']:
            scene = entry['scene']
            if scene['kind'] != 'contour' or scene['field'] != 'SV_P' or scene.get('boundary_value') or scene.get('node_values'):
                raise ValueError('extraction must use stored native face SV_P, no inference or smoothing')
            for row in entry['surfaces']:
                surface = row['surface']
                zone = zones[surface]
                if not first <= zone['first'] <= zone['last'] <= last:
                    raise ValueError(f'raw face pressure selection does not cover {surface}')
                chosen = pressure[zone['first'] - first:zone['last'] - first + 1]
                cache = (manifest_path.parent / row['npz']).resolve()
                if not cache.is_relative_to(manifest_path.parent):
                    raise ValueError('boundary NPZ must be beside the extraction manifest')
                sources.append(file_record(cache))
                with np.load(cache) as arrays:
                    values = arrays['values']
                    if not np.array_equal(chosen, values):
                        raise ValueError(f'FileSession and direct CFF face ID slices disagree on {surface}')
                    stats, radius, areas = section_pressure(arrays['vertices'], arrays['connectivity'], values,
                                                            planarity_m=limits['planarity_m'])
                table = target / f'{surface}.csv'
                with table.open('x', newline='', encoding='utf-8') as fp:
                    writer = csv.writer(fp)
                    writer.writerow(['x', 'y', 'area_m2', 'fluent_face_id'])
                    writer.writerows(zip(radius, values, areas, range(zone['first'], zone['last'] + 1), strict=True))
                ref = reference[surface]
                error = comparison_error(stats['value_pa'], ref, 'Pa', limits['near_zero_pa'])
                cap = limits['atol_pa'] + (limits['rtol'] * abs(ref) if error['relative_error'] is not None else 0)
                results.append({**stats, **error, 'surface': surface, 'zone_id': zone['id'],
                                'reference_pa': ref, 'allowable_delta_pa': cap, 'meets_reference': error['absolute_error'] <= cap,
                                'face_table': table.relative_to(run).as_posix(), 'direct_cff_values_exact': True})
    ok = sorted(row['surface'] for row in results) == sorted(reference) and all(row['meets_reference'] for row in results)
    output = target / 'result.json'
    save(output, {'op_id': op_id, 'definitions': plan, 'sources': sources, 'input_fingerprints': [case, data],
                  'time_or_set': 'single steady saved set 1, phase 1', 'location': 'face',
                  'status': 'CONSISTENT' if ok else 'FAIL', 'samples': results})
    if not ok:
        raise RuntimeError(f'boundary weighted pressure disagrees with the reference: {output}')
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run', type=Path)
    parser.add_argument('--op-id', required=True)
    args = parser.parse_args()
    print(run_operator(args.run.resolve(), args.op_id))

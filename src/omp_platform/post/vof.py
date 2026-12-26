"""Read-only CFF preview of cell-register filling, independent of Fluent initialization."""
from __future__ import annotations

import math
from pathlib import Path

import h5py
import numpy as np

from .cff_pair import _scalar, cell_shards, read_cell_field
from .connectivity import _spans, zone_table


def _neighbours(mesh, name, faces, cells):
    group = mesh['faces/' + name]
    values = np.empty(faces, dtype=np.int64)
    for lo, hi, shard in cell_shards(group, faces):
        if shard.ndim != 1 or shard.dtype.kind not in 'ui':
            raise ValueError('invalid_mesh_adjacency:' + name)
        shard.read_direct(values, dest_sel=np.s_[lo-1:hi])
    if values.min() < (1 if name == 'c0' else 0) or values.max() > cells:
        raise ValueError('invalid_mesh_adjacency:' + name)
    return values - 1


def _triangles(points, group, total):
    """Triangulate polygon loops about their vertex means, in bounded blocks."""
    cursor = 0
    for lo, hi, shard in _spans(group, total):
        if lo != cursor or shard['nnodes'].shape != (hi-lo,) or shard['nnodes'].dtype.kind not in 'iu':
            raise ValueError('incomplete_face_spans')
        ids = shard['nodes']
        offset = 0
        for start in range(lo, hi, 16384):
            stop = min(start+16384, hi)
            sizes = shard['nnodes'][start-lo:stop-lo].astype(np.int64)
            if sizes.min() < 3 or sizes.max() > 4096:
                raise ValueError('invalid_polygon_size')
            ends = np.cumsum(sizes)
            rows = ids[offset:offset+ends[-1]]
            if (rows.shape != (ends[-1],) or rows.dtype.kind not in 'ui'
                    or rows.min() < 1 or rows.max() > len(points)):
                raise ValueError('invalid_polygon_nodes')
            offset += int(ends[-1])
            first = ends - sizes
            a = points[rows-1]
            b = np.roll(a, -1, axis=0)
            b[ends-1] = a[first]
            center = np.add.reduceat(a, first, axis=0) / sizes[:, None]
            c = np.repeat(center, sizes, axis=0)
            normal = np.cross(a-c, b-c)
            det = np.einsum('ij,ij->i', c, normal)
            volume = np.add.reduceat(det, first)
            moment = np.add.reduceat((a+b+c)*det[:, None], first, axis=0)
            area = np.add.reduceat(normal, first, axis=0)
            yield slice(start, stop), np.column_stack((volume, moment, area, np.linalg.norm(area, axis=1)))
        if offset != len(ids):
            raise ValueError('extraneous_polygon_nodes')
        cursor = hi
    if cursor != total:
        raise ValueError('incomplete_face_coverage')


def cell_geometry(mesh):
    """Integrate oriented tetrahedra with a common origin to recover volumes and centroids."""
    count, total, n = (_scalar(mesh.attrs[k]) for k in ('cellCount', 'faceCount', 'nodeCount'))
    if _scalar(mesh.attrs['dimension']) != 3 or min(count, total, n) < 1:
        raise ValueError('expected a nonempty 3D mesh')
    points = read_cell_field(mesh['nodes/coords']).astype(float)
    if points.shape != (n, 3) or not np.isfinite(points).all():
        raise ValueError('invalid_mesh_coordinates')
    origin = (points.min(axis=0) + points.max(axis=0)) / 2
    points -= origin
    owners = _neighbours(mesh, 'c0', total, count)
    others = _neighbours(mesh, 'c1', total, count)
    if np.any(owners == others):
        raise ValueError('self_adjacent_face')
    cells = np.zeros((count, 8))
    for span, values in _triangles(points, mesh['faces/nodes'], total):
        # CFF normals point into c0. Both cells accumulate positive unsigned surface area.
        other = others[span]
        interior = other >= 0
        np.add.at(cells, other[interior], values[interior])
        values[:, :7] *= -1
        np.add.at(cells, owners[span], values)
    if (not np.isfinite(cells).all() or np.any(cells[:, 0] <= 0) or np.any(cells[:, 7] <= 0)
            or np.any(np.linalg.norm(cells[:, 4:7], axis=1) > 1.e-7*cells[:, 7])):
        raise ValueError('invalid_cell_volume_or_unclosed_surface')
    centers = origin + cells[:, 1:4] / (4*cells[:, 0, None])
    if not np.isfinite(centers).all():
        raise ValueError('invalid_cell_centroid')
    return centers, cells[:, 0]/6, owners, others


def patch_inventory(centers, volumes, patch):
    low, high = (np.asarray(patch[k], dtype=float) for k in ('min_point_m', 'max_point_m'))
    if (low.shape != (3,) or high.shape != (3,) or not np.isfinite([low, high]).all() or not (low < high).all()
            or centers.shape != (len(volumes), 3) or not np.isfinite(centers).all()
            or not np.isfinite(volumes).all() or not (volumes > 0).all()):
        raise ValueError('invalid_patch_geometry')
    inside = np.all((low <= centers) & (centers <= high), axis=1)
    if not inside.any() or inside.all():
        raise ValueError('patch must split the cell centroids into two nonempty sets')
    fraction = np.where(inside, patch['inside_fraction'], patch['outside_fraction'])
    if not np.isfinite(fraction).all() or fraction.min() < 0 or fraction.max() > 1 or fraction.min() == fraction.max():
        raise ValueError('invalid_patch_fractions')
    return inside, fraction


def _region_cells(mesh, spec, count, owners, others):
    """Validate the registered raw mesh by cell IDs, including internal connections."""
    cells = zone_table(mesh, 'cells', ('id', 'minId', 'maxId'))
    if cells.keys() != set(spec['region_bindings'].values()):
        raise ValueError('vof_cell_zone_coverage')
    regions = {role: cells[name] for role, name in spec['region_bindings'].items()}
    ids = np.zeros(count, dtype=np.int64)
    slices = {}
    for role, row in regions.items():
        start, stop = row['minId']-1, row['maxId']
        if not 0 <= start < stop <= count or ids[start:stop].any():
            raise ValueError('vof_cell_span_mismatch')
        ids[start:stop] = row['id']
        slices[role] = slice(start, stop)
    if not ids.all():
        raise ValueError('vof_incomplete_cell_coverage')
    faces = zone_table(mesh, 'faces', ('id', 'zoneType', 'minId', 'maxId'))
    boundaries = {v['zone']: role for role, v in spec['bindings'].items()}
    interfaces = {v['zone']: role for role, v in spec['interface_bindings'].items()}
    if (boundaries.keys() | interfaces.keys()) - faces.keys():
        raise ValueError('vof_missing_face_zone')
    cursor = 0
    for name, face in sorted(faces.items(), key=lambda pair: pair[1]['minId']):
        start, stop = face['minId'] - 1, face['maxId']
        if not cursor == start < stop <= len(owners):
            raise ValueError('vof_invalid_face_span')
        cursor = stop
        a, b = owners[start:stop], others[start:stop]
        if name in boundaries:
            role = boundaries[name]
            bc = spec['boundaries'][role]
            expected = {'wall': 3, 'pressure-outlet': 5, 'symmetry': 7}[bc['kind']]
            ok = (face['zoneType'] == expected and (b == -1).all() and (ids[a] == regions[bc['region']]['id']).all()
                  and spec['bindings'][role].get('zone_id') in (None, face['id']))
        elif name in interfaces:
            contact = spec['interfaces'][interfaces[name]]
            x, y = (regions[contact[k]]['id'] for k in ('region_a', 'region_b'))
            ok = (face['zoneType'] in (2, 15) and (b >= 0).all()
                  and (((ids[a] == x) & (ids[b] == y)) | ((ids[a] == y) & (ids[b] == x))).all())
        else:
            ok = face['zoneType'] == 2 and (b >= 0).all() and (ids[a] == ids[b]).all()
        if not ok:
            raise ValueError('vof_face_binding_mismatch:' + name)
    if cursor != len(owners):
        raise ValueError('vof_incomplete_face_coverage')
    return slices


def _edge_envelope(centers, owners, others, fraction, level):
    """Linear cell-centre crossings estimate an initialized interface, not Fluent facet extrema."""
    internal = others >= 0
    a, b = owners[internal], others[internal]
    crossing = ((fraction[a] < level) != (fraction[b] < level))
    a, b = a[crossing], b[crossing]
    if not a.size:
        raise ValueError('vof_patch_has_no_connected_interface')
    t = (level - fraction[a]) / (fraction[b] - fraction[a])
    xyz = centers[a] + (centers[b] - centers[a])*t[:, None]
    return dict(crossings=int(a.size), min_m=xyz.min(axis=0).tolist(), max_m=xyz.max(axis=0).tolist())


def replay_patch(steps, spec, centers, expected):
    """Compare the compiled primary-phase commands with the geometric mask in raw cell order."""
    register = steps['cell_register']
    kind = register['type']
    box = kind['hexahedron']
    low, high = (np.asarray(box[k], dtype=float) for k in ('min_point', 'max_point'))
    if (kind['option'] != 'hexahedron' or box['inside'] is not True or low.shape != high.shape
            or low.shape != (3,) or not np.isfinite([low, high]).all() or not (low < high).all()):
        raise ValueError('invalid_vof_register')
    selected = np.logical_and.reduce([centers[:, k] >= low[k] for k in range(3)] +
                                     [centers[:, k] <= high[k] for k in range(3)])
    zones = sorted(spec['region_bindings'].values())
    commands = steps['commands']
    if len(commands) != 2:
        raise ValueError('invalid_vof_patch_sequence')
    field = np.full(len(centers), np.nan)
    for i, command in enumerate(commands):
        if (command['domain'] != spec['vof']['primary'] or command['variable'] != 'mp'
                or command['use_custom_field_function'] is not False
                or command['cell_zones'] != ([] if i else zones)
                or command['registers'] != ([register['name']] if i else [])):
            raise ValueError('invalid_vof_patch_target')
        field[selected if i else slice(None)] = command['value']
    difference = np.abs(field - expected)
    if not np.isfinite(difference).all() or difference.max() > 1e-12:
        raise ValueError('vof_patch_field_mismatch')
    return dict(cells_compared=len(field), max_abs_fraction_error=float(difference.max()))


def preview_mesh(path, spec, *, patch_steps=None):
    """Validate topology and estimate initial phase inventories without loading a solver."""
    from ..meshing.h5_audit import audit_mesh_h5
    from ..store import sha256_file
    from ..tx.vof import compile_patch

    source, vof = spec['source'], spec['vof']
    audit = audit_mesh_h5(path)
    if audit.get('sha256') != source['sha256']:
        raise ValueError('vof_source_hash_mismatch')
    if audit.get('coord_unit') != 'm' or not audit.get('bbox_m') or audit['non_finite_coord_count']:
        raise ValueError('vof_mesh_requires_confirmed_si_coordinates')
    with h5py.File(path, 'r') as handle:
        mesh = handle['meshes/1']
        centers, volumes, owners, others = cell_geometry(mesh)
        if source.get('cell_count') not in (None, len(volumes)):
            raise ValueError('vof_mesh_cell_count_mismatch')
        regions = _region_cells(mesh, spec, len(volumes), owners, others)
    if sha256_file(path) != source['sha256']:
        raise ValueError('vof_mesh_changed_during_preview')
    patch = vof['patch']
    inside, alpha = patch_inventory(centers, volumes, patch)
    primary = alpha if patch['phase'] == vof['primary'] else 1. - alpha

    replay = replay_patch(compile_patch(spec) if patch_steps is None else patch_steps, spec, centers, primary)

    def totals(span):
        v, f = volumes[span], primary[span]
        return dict(cells=len(v), selected_cells=int(inside[span].sum()), volume_m3=float(v.sum()),
                    phase_volume_m3={vof['primary']: float((v*f).sum()), vof['secondary']: float((v*(1.-f)).sum())})

    envelopes = {}
    for report in spec['measurements'].values():
        iso = report.get('iso_surface')
        if not iso:
            continue
        key = iso['phase'] + '@' + str(iso['value'])
        if key not in envelopes:
            field = primary if iso['phase'] == vof['primary'] else 1. - primary
            envelopes[key] = _edge_envelope(centers, owners, others, field, iso['value'])
    return dict(source_sha256=source['sha256'], bbox_m=audit['bbox_m'], node_count=audit['node_count'],
                selection='polyhedral_cell_centroid_inclusive_box', **totals(slice(None)),
                regions={key: totals(span) for key, span in regions.items()}, initial_edge_crossings=envelopes,
                offline_patch_replay=replay)


def preview_run(run_dir):
    """Use the anchored Run inputs. No solver, grants, guessed phase indices or result registration."""
    from ..security import resolve_confined_path
    from ..store import RunStore, sha256_file
    from ..tx import compile_transaction_plan
    from ..tx.capabilities import assess_physical_wellposedness

    run = Path(run_dir).resolve(strict=True)
    if run.parent.name != 'runs' or not (run / '.evidence/state.db').is_file():
        raise ValueError('vof_preview_requires_registered_run')
    store = RunStore(run)
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity.get('ok') or not integrity.get('anchored') or not integrity.get('spec', {}).get('vof'):
        raise ValueError('vof_preview_requires_frozen_vof_spec')
    spec = integrity['spec']
    project = run.parent.parent
    inputs = project / 'inputs'
    if sha256_file(inputs / 'input_manifest.json') != integrity['input_manifest_sha256']:
        raise ValueError('vof_input_manifest_mismatch')
    path = resolve_confined_path(project / spec['source']['rel_path'], [inputs], must_exist=True)
    plan = compile_transaction_plan(spec, {'solve_spec': True}, registered_source=str(path))
    patch = next(op.params['volume_fraction_patch'] for op in plan.ops if op.op_type == 'initialize')
    return dict(status='ok', scope='offline_initial_field_preview', live_solve=False,
                live_status='unavailable', live_reason='vof_phase_binding_unverified',
                spec_sha256=integrity['spec_sha256'], operations=[op.op_type for op in plan.ops],
                physics=assess_physical_wellposedness(spec), patch=spec['vof']['patch'], patch_steps=patch,
                mesh=preview_mesh(path, spec, patch_steps=patch))

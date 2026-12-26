"""Cell-level validation of raw CFF fluid meshes before a solver assigns zone-level neighbours."""
from __future__ import annotations

import numpy as np

from .cff_pair import cell_shards
from .connectivity import zone_table

FACE_TYPES = {'wall': 3, 'symmetry': 7, 'velocity-inlet': 10, 'pressure-inlet': 4,
              'pressure-outlet': 5, 'mass-flow-inlet': 20}


def neighbours(mesh, name, faces, cells):
    group = mesh['faces/' + name]
    values = np.empty(faces, dtype=np.int64)
    for lo, hi, shard in cell_shards(group, faces):
        if shard.ndim != 1 or shard.dtype.kind not in 'ui':
            raise ValueError('invalid_mesh_adjacency:' + name)
        shard.read_direct(values, dest_sel=np.s_[lo-1:hi])
    if values.min() < (1 if name == 'c0' else 0) or values.max() > cells:
        raise ValueError('invalid_mesh_adjacency:' + name)
    return values - 1


def region_cells(mesh, spec, count, owners, others):
    """Validate the registered raw mesh by cell IDs, including internal connections."""
    cells = zone_table(mesh, 'cells', ('id', 'minId', 'maxId'))
    if cells.keys() != set(spec['region_bindings'].values()):
        raise ValueError('regional_cell_zone_coverage')
    regions = {role: cells[name] for role, name in spec['region_bindings'].items()}
    ids = np.zeros(count, dtype=np.int64)
    slices = {}
    for role, row in regions.items():
        start, stop = row['minId']-1, row['maxId']
        if not 0 <= start < stop <= count or ids[start:stop].any():
            raise ValueError('regional_cell_span_mismatch')
        ids[start:stop] = row['id']
        slices[role] = slice(start, stop)
    if not ids.all():
        raise ValueError('regional_incomplete_cell_coverage')
    faces = zone_table(mesh, 'faces', ('id', 'zoneType', 'minId', 'maxId'))
    boundaries = {v['zone']: role for role, v in spec['bindings'].items()}
    interfaces = {v['zone']: role for role, v in spec['interface_bindings'].items()}
    if (boundaries.keys() | interfaces.keys()) - faces.keys():
        raise ValueError('regional_missing_face_zone')
    links = {}
    cursor = 0
    for name, face in sorted(faces.items(), key=lambda pair: pair[1]['minId']):
        start, stop = face['minId'] - 1, face['maxId']
        if not cursor == start < stop <= len(owners):
            raise ValueError('regional_invalid_face_span')
        cursor = stop
        a, b = owners[start:stop], others[start:stop]
        if name in boundaries:
            role = boundaries[name]
            bc = spec['boundaries'][role]
            expected = FACE_TYPES[bc['kind']]
            if peer := bc.get('shadow_region'):
                linked = (b >= 0).all() and (ids[b] == regions[peer]['id']).all()
                links[name] = dict(kind='wall', shadow_region=peer, faces=stop-start, owner=bc['region'])
            else:
                linked = (b == -1).all()
            ok = (face['zoneType'] == expected and linked and (ids[a] == regions[bc['region']]['id']).all()
                  and spec['bindings'][role].get('zone_id') in (None, face['id']))
        elif name in interfaces:
            contact = spec['interfaces'][interfaces[name]]
            x, y = (regions[contact[k]]['id'] for k in ('region_a', 'region_b'))
            forward = (ids[a] == x).all() and (ids[b] == y).all()
            reverse = (ids[a] == y).all() and (ids[b] == x).all()
            ok = (contact['kind'] == 'fluid-continuity' and face['zoneType'] in (2, 15)
                  and (b >= 0).all() and (forward or reverse))
            links[name] = dict(kind='fluid-continuity', source_type=face['zoneType'], faces=stop-start,
                               c0_region=contact['region_a' if forward else 'region_b'])
        else:
            ok = face['zoneType'] == 2 and (b >= 0).all() and (ids[a] == ids[b]).all()
        if not ok:
            raise ValueError('regional_face_binding_mismatch:' + name)
    if cursor != len(owners):
        raise ValueError('regional_incomplete_face_coverage')
    return slices, links

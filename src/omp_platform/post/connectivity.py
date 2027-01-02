"""Fluent CFF global-ID connectivity. Face loops point into c0 and out of c1."""
from collections import Counter

import numpy as np

from .cff_pair import _scalar, cell_shards, read_cell_field


def zone_table(mesh, group, keys):
    topo = mesh[group + '/zoneTopology']
    names = topo['name'].asstr()[0].split(';')
    rows = {}
    ids = set()
    for name, *values in zip(names, *(topo[k][:] for k in keys), strict=True):
        row = dict(zip(keys, map(_scalar, values), strict=True))
        if not name or name in rows or row['id'] <= 0 or row['id'] in ids:
            raise ValueError(f'ambiguous_zone:{group}:{name}')
        ids.add(row['id'])
        rows[name] = row
    return rows


def check_contact_pair(faces, name, other, a, b, *, nonconformal):
    """Check mutual wall shadows and the ordered adjacent region IDs, not face indices."""
    wa, wb = faces[name], faces[other]
    for side, peer, owner, neighbour in ((wa, wb, a, b), (wb, wa, b, a)):
        if (side['zoneType'] != 3 or side['c0'] != owner or side['shadowZoneId'] != peer['id']
                or side['c1'] not in ((neighbour,) if nonconformal else (0, neighbour))):
            raise ValueError(f'regional_contact_mismatch:{name}:{other}')


def zone_ranges(mesh):
    topo = mesh['faces/zoneTopology']
    names = topo['name'].asstr()[0].split(';')
    entries = sorted(zip(topo['minId'][:], topo['maxId'][:], names, topo['c1'][:], strict=True))
    zones = {}
    cursor = 0
    for lo, hi, name, neighbour in entries:
        lo, hi, neighbour = map(_scalar, (lo, hi, neighbour))
        if not name or name in zones or lo != cursor+1 or hi < lo:
            raise ValueError('Invalid face zone coverage')
        zones[name] = (slice(cursor, hi), neighbour != 0)
        cursor = hi
    if cursor != _scalar(mesh.attrs['faceCount']):
        raise ValueError('Missing face zone')
    return zones


def _spans(group, total):
    parts = []
    for shard in group.values():
        lo, hi = (_scalar(shard.attrs[k]) for k in ('minId', 'maxId'))
        if not 1 <= lo <= hi <= total:
            raise ValueError('Invalid face shard bounds')
        parts.append((lo-1, hi, shard))
    cursor = 0
    for lo, hi, shard in sorted(parts, key=lambda p:p[0]):
        if lo < cursor:
            raise ValueError('Overlapping connectivity')
        yield lo, hi, shard
        cursor = hi


_FACE_BLOCK = 16384
_NODE_BLOCK = 8192
_VERTEX_BLOCK = 131072


def nci_zones(mesh, spans):
    """Match each SP0 NCI vector dataset to exactly one global face zone."""
    interface = mesh['faces'].get('interface')
    if interface is None or 'nciTopology' not in interface:
        return {}
    by_span = {(s.start + 1, s.stop): name for name, (s, _) in spans.items()}
    table = interface['nciTopology']
    if table.ndim != 2 or table.shape[1] < 3 or table.dtype.kind not in 'iu':
        raise ValueError('Invalid NCI topology layout')
    zones = {}
    ids = set()
    for zid, first, last in table[:, :3].tolist():
        name = by_span.get((first, last))
        if not name or name in zones or zid <= 0 or zid in ids or str(zid) not in interface:
            raise ValueError('Invalid NCI topology range')
        ids.add(zid)
        zones[name] = interface[str(zid)]
    return zones


def _gather_points(parts, ends, ids, dim):
    """Read bounded coordinate tiles, including loops crossing coordinate shards."""
    lo, hi = int(ids.min()), int(ids.max())
    if lo < 1 or hi > ends[-1]:
        raise ValueError('Face node index out of range')
    part = int(np.searchsorted(ends, lo))
    if hi <= ends[part] and hi - lo < _NODE_BLOCK:
        first, _, ds = parts[part]
        return ds[lo-first:hi-first+1].astype(np.float64, copy=False)[ids-lo]
    unique, inverse = np.unique(ids, return_inverse=True)
    coords = np.empty((len(unique), dim), dtype=np.float64)
    pos = 0
    while pos < len(unique):
        start = int(unique[pos])
        first, last, ds = parts[int(np.searchsorted(ends, start))]
        stop = int(np.searchsorted(unique, min(last, start + _NODE_BLOCK - 1), side='right'))
        end = int(unique[stop-1])
        coords[pos:stop] = ds[start-first:end-first+1][unique[pos:stop]-start]
        pos = stop
    return coords[inverse]


def _loop_areas(points, sizes, dim, depth):
    if dim == 2:
        return np.linalg.norm(points[1::2] - points[::2], axis=1) * depth
    # Translation before the vector-area sum avoids cancellation on offset CAD meshes.
    starts = np.empty(len(sizes), dtype=np.int64)
    starts[0] = 0
    np.cumsum(sizes[:-1], out=starts[1:])
    points -= np.repeat(points[starts], sizes, axis=0)
    # Each face starts at its own origin, so cross-face and closing edges contribute zero.
    edges = np.cross(points[:-1], points[1:])
    return .5 * np.linalg.norm(np.add.reduceat(edges, starts, axis=0), axis=1)


def _ordinary_blocks(mesh, zones, dim, depth):
    parts = cell_shards(mesh['nodes/coords'], _scalar(mesh.attrs['nodeCount']) if 'nodeCount' in mesh.attrs else None)
    if parts[0][2].shape[1:] != (dim,):
        raise ValueError('Invalid coordinate dimension')
    ends = np.array([last for _, last, _ in parts], dtype=np.int64)
    cursor = index = 0
    total = _scalar(mesh.attrs['faceCount'])
    for lo, hi, group in _spans(mesh['faces/nodes'], total):
        counts, flat = group['nnodes'], group['nodes']
        if (lo != cursor or counts.shape != (hi-lo,) or counts.dtype.kind not in 'iu'
                or flat.ndim != 1 or flat.dtype.kind not in 'iu'):
            raise ValueError('Invalid face node shard span')
        cursor = hi
        if index == len(zones) or zones[index][0] >= hi:
            continue
        offset = 0
        for start in range(lo, hi, _FACE_BLOCK):
            stop = min(start + _FACE_BLOCK, hi)
            sizes = counts[start-lo:stop-lo].astype(np.int64, copy=False)
            if sizes.min() < 0 or sizes.max() > len(flat):
                raise ValueError('Invalid face node count')
            offsets = np.empty(len(sizes) + 1, dtype=np.int64)
            offsets[0] = offset
            np.cumsum(sizes, out=offsets[1:])
            offsets[1:] += offset
            offset = int(offsets[-1])
            if offset > len(flat):
                raise ValueError('Invalid face node shard span')
            while index < len(zones) and zones[index][0] < stop:
                first, last, name = zones[index]
                left, right = max(start, first) - start, min(stop, last) - start
                selected = sizes[left:right]
                if selected.min() < dim or (dim == 2 and selected.max() != 2):
                    raise ValueError('Invalid face node loop')
                while left < right:
                    end = right
                    if offsets[right] - offsets[left] > _VERTEX_BLOCK:
                        end = int(np.searchsorted(offsets, offsets[left] + _VERTEX_BLOCK, side='right')) - 1
                        if end == left:
                            raise ValueError('Face exceeds vertex batch capacity')
                    ids = flat[offsets[left]:offsets[end]].astype(np.int64, copy=False)
                    points = _gather_points(parts, ends, ids, dim)
                    yield name, start + left, _loop_areas(points, sizes[left:end], dim, depth)
                    left = end
                if last > stop:
                    break
                index += 1
        if offset != len(flat):
            raise ValueError('Invalid face node shard span')
    if cursor != total or index != len(zones):
        raise ValueError('Missing face node shard')


def face_area_blocks(mesh, spans, nci, names, depth_m):
    """Yield (zone, zero-based global start, SI areas) without full-mesh arrays."""
    dim = _scalar(mesh.attrs['dimension'])
    if dim not in (2, 3) or not np.isfinite(depth_m) or depth_m <= 0:
        raise ValueError('Invalid face area dimension or depth')
    ordinary = []
    for name in names:
        if name not in spans:
            raise ValueError('Missing face zone:' + name)
        span = spans[name][0]
        if name not in nci:
            ordinary.append((span.start, span.stop, name))
            continue
        vectors = nci[name]['area']
        count = span.stop - span.start
        if vectors.ndim != 2 or vectors.shape[0] != count or vectors.shape[1] < dim:
            raise ValueError('Invalid NCI area vector layout')
        for offset in range(0, count, _FACE_BLOCK):
            block = vectors[offset:offset+_FACE_BLOCK, :dim].astype(np.float64, copy=False)
            values = np.linalg.norm(block, axis=1)
            if dim == 2:
                values *= depth_m
            if not np.isfinite(values).all() or values.min() <= 0:
                raise ValueError('Invalid NCI face area')
            yield name, span.start + offset, values
    if ordinary:
        for name, start, values in _ordinary_blocks(mesh, sorted(ordinary), dim, depth_m):
            if not np.isfinite(values).all() or values.min() <= 0:
                raise ValueError('Invalid polygon face area')
            yield name, start, values


def zone_face_areas(mesh, names, depth_m=1.0):
    """Materialize only requested face zones, in global ID order within each zone."""
    spans = zone_ranges(mesh)
    result = {}
    for name, start, block in face_area_blocks(mesh, spans, nci_zones(mesh, spans), set(names), depth_m):
        span = spans[name][0]
        if name not in result:
            result[name] = np.empty(span.stop - span.start, dtype=np.float64)
        offset = start - span.start
        result[name][offset:offset + len(block)] = block
    return result


def _adjacency(group, total, count, expected):
    result = np.full(total, -1, dtype=np.int64)
    for lo, hi, shard in _spans(group, total):
        if shard.dtype.kind not in 'ui' or shard.shape != (hi-lo,):
            raise ValueError('Invalid cell reference shard')
        ids = shard[:]
        if ids.min() < 1 or ids.max() > count:
            raise ValueError('Invalid cell ID')
        result[lo:hi] = ids-1
    if not np.all((result >= 0) == expected):
        raise ValueError('Missing or extraneous adjacency')
    return result


def face_topology(mesh):
    points = read_cell_field(mesh['nodes/coords'])
    dim = _scalar(mesh.attrs['dimension'])
    total, count = (_scalar(mesh.attrs[k]) for k in ('faceCount','cellCount'))
    if (dim not in (2,3) or points.shape != (_scalar(mesh.attrs['nodeCount']), dim)
            or not np.isfinite(points).all() or min(total, count) < 1):
        raise ValueError('Invalid mesh coordinates')
    zones = zone_ranges(mesh)
    nci = nci_zones(mesh, zones)
    topo = mesh['faces/zoneTopology']
    interior = np.zeros(total, dtype=bool)
    if 'c0' in topo and 'zoneType' in topo:
        names = topo['name'].asstr()[0].split(';')
        c0_ids = topo['c0'][:]
        c1_ids = topo['c1'][:]
        ztypes = topo['zoneType'][:]
        shadow_ids = topo['shadowZoneId'][:] if 'shadowZoneId' in topo else np.zeros(len(names), dtype=np.int64)
        has_owner = np.zeros(total, dtype=bool)
        for name, c0_zone, c1_zone, ztype, sh_id in zip(names, c0_ids, c1_ids, ztypes, shadow_ids, strict=True):
            span, active_c1 = zones[name]
            if int(c0_zone) == 0:
                # Fluent FTM/meshing switch_to_solver retains dead CAD face zones (zoneType=40, c0=0, c1=0).
                if int(c1_zone) != 0 or int(ztype) != 40:
                    raise ValueError('Missing or extraneous adjacency')
                continue
            has_owner[span] = True
            # In Fluent CFF HDF5, faces/c1 is populated iff c1 != 0 and shadowZoneId == 0.
            # Coupled walls (conformal or NCI) and periodic/shadow zones (shadowZoneId != 0) omit faces/c1.
            interior[span] = active_c1 and int(sh_id) == 0
    else:
        has_owner = True
        for name, (span, active_c1) in zones.items():
            interior[span] = False if name in nci else active_c1
    owners = _adjacency(mesh['faces/c0'], total, count, has_owner)
    others = _adjacency(mesh.get('faces/c1', {}), total, count, interior)
    nci_mask = np.zeros(total, dtype=bool)
    for name in nci:
        span = zones[name][0]
        nci_mask[span] = True
        owners[span] = -1
        others[span] = -1
    if ((owners >= 0) & (owners == others)).any():
        raise ValueError('Self-adjacent face')
    faces = []
    for lo, hi, shard in _spans(mesh['faces/nodes'], total):
        sizes, ids = shard['nnodes'][:], shard['nodes'][:]
        active_sizes = sizes[~nci_mask[lo:hi]]
        if (lo != len(faces) or sizes.shape != (hi-lo,) or sizes.dtype.kind not in 'iu' or ids.dtype.kind not in 'iu'
                or (active_sizes.size and active_sizes.min() < dim)
                or (dim == 2 and active_sizes.size and active_sizes.max() != 2)
                or ids.shape != (int(sizes.sum()),)
                or (ids.size and (ids.min() < 1 or ids.max() > len(points)))):
            raise ValueError('Incomplete face connectivity')
        faces.extend(np.split(ids.astype(np.int64)-1, np.cumsum(sizes[:-1], dtype=np.int64)))
    if len(faces) != total:
        raise ValueError('Missing face shard')
    if any(len(set(face)) != len(face) for i, face in enumerate(faces) if not nci_mask[i]):
        raise ValueError('Repeated face vertex')
    return points,faces,zones,owners,others


def connectivity(mesh, *, adjacent=None):
    points,faces,zones,owners,others = face_topology(mesh)
    if adjacent is not None and 'cells/zoneTopology' in mesh:
        # Only a shared interior face in the same cell zone authorizes smoothing.
        labels = np.full(_scalar(mesh.attrs['cellCount']), -1, dtype=np.int64)
        topo = mesh['cells/zoneTopology']
        for i, (lo, hi) in enumerate(zip(topo['minId'][:], topo['maxId'][:], strict=True)):
            labels[int(lo)-1:int(hi)] = i
        mask = (owners >= 0) & (others >= 0)
        for a, b in zip(owners[mask], others[mask]):
            if labels[a] >= 0 and labels[a] == labels[b]:
                adjacent.add((min(a,b), max(a,b)))
    dim = points.shape[1]
    cells = [[] for _ in range(_scalar(mesh.attrs['cellCount']))]
    for face, owner, other in zip(faces, owners, others, strict=True):
        if owner < 0:
            continue
        loop = face.tolist()
        cells[owner].append(loop[::-1] if dim == 3 else loop)
        if other >= 0:
            cells[other].append(loop if dim == 3 else loop[::-1])
    return points, faces, {z:span for z,(span,_) in zones.items()}, cells


def _polygon(edges):
    links = dict(edges)
    if len(edges) < 3 or len(links) != len(edges):
        raise ValueError('Invalid polygon edges')
    start = node = edges[0][0]
    result = [len(edges)]
    while node in links:
        result.append(node)
        node = links.pop(node)
    if links or node != start:
        raise ValueError('Open or disconnected polygon')
    return result


def volume_grid(points, cells):
    import pyvista as pv
    if points.shape[1] == 2:
        return pv.PolyData(np.column_stack((points, np.zeros(len(points)))),
                           np.concatenate([_polygon(edges) for edges in cells]))
    # Encode explicit polygon loops, not a convex hull or an unconstrained tetrahedralization.
    stream = []
    for loops in cells:
        edges = Counter((a,b) for face in loops for a,b in zip(face,face[1:]+face[:1]))
        if len(loops) < 4 or any(n != 1 or edges[b,a] != 1 for (a,b),n in edges.items()):
            raise ValueError('Open or non-manifold polyhedron')
        stream.extend((1+len(loops)+len(edges), len(loops)))
        for face in loops:
            stream.append(len(face))
            stream.extend(face)
    grid = pv.UnstructuredGrid(np.asarray(stream,dtype=np.int64),
                               np.full(len(cells), pv.CellType.POLYHEDRON, np.uint8), points)
    volumes = grid.compute_cell_sizes(length=False, area=False)['Volume']
    if grid.n_cells != len(cells) or not np.isfinite(volumes).all() or np.any(volumes <= 0):
        raise ValueError('Invalid polyhedron volume')
    return grid

"""Fluent CFF global-ID connectivity. Face loops point into c0 and out of c1."""
from collections import Counter

import numpy as np

from .cff_pair import _scalar, read_cell_field


def zone_ranges(mesh):
    topo = mesh['faces/zoneTopology']
    names = topo['name'].asstr()[0].split(';')
    entries = sorted(zip(topo['minId'][:], topo['maxId'][:], names, topo['c1'][:], strict=True))
    zones = {}
    cursor = 0
    for lo, hi, name, neighbour in entries:
        if not name or name in zones or int(lo) != cursor+1 or hi < lo:
            raise ValueError('Invalid face zone coverage')
        zones[name] = (slice(cursor, int(hi)), int(neighbour) != 0)
        cursor = int(hi)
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
    interior = np.zeros(total, dtype=bool)
    for span, active in zones.values():
        interior[span] = active
    owners = _adjacency(mesh['faces/c0'], total, count, True)
    others = _adjacency(mesh.get('faces/c1', {}), total, count, interior)
    if (owners == others).any():
        raise ValueError('Self-adjacent face')
    faces = []
    for lo, hi, shard in _spans(mesh['faces/nodes'], total):
        sizes, ids = shard['nnodes'][:], shard['nodes'][:]
        if (lo != len(faces) or sizes.shape != (hi-lo,) or sizes.dtype.kind not in 'iu' or ids.dtype.kind not in 'iu'
                or sizes.min() < dim or (dim == 2 and sizes.max() != 2) or ids.shape != (int(sizes.sum()),)
                or ids.min() < 1 or ids.max() > len(points)):
            raise ValueError('Incomplete face connectivity')
        faces.extend(np.split(ids.astype(np.int64)-1, np.cumsum(sizes[:-1], dtype=np.int64)))
    if len(faces) != total:
        raise ValueError('Missing face shard')
    if any(len(set(face)) != len(face) for face in faces):
        raise ValueError('Repeated face vertex')
    return points,faces,zones,owners,others


def connectivity(mesh):
    points,faces,zones,owners,others = face_topology(mesh)
    dim = points.shape[1]
    cells = [[] for _ in range(_scalar(mesh.attrs['cellCount']))]
    for face, owner, other in zip(faces, owners, others, strict=True):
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

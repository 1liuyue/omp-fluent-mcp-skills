"""Geometry-only checks for wall-adjacent cells in a validated three-dimensional CFF mesh."""
from __future__ import annotations

import numpy as np

from .cff_pair import read_cell_field
from .vof import _face_fans


def face_metrics(inward, displacement, v0, v1):
    """Compare c1-to-c0 displacement with the polygon area vector pointing into c0."""
    count = len(inward)
    if (inward.shape != (count, 3) or displacement.shape != inward.shape
            or v0.shape != (count,) or v1.shape != (count,) or (v0 <= 0).any() or (v1 <= 0).any()):
        raise ValueError('invalid_neighbor_geometry')
    scale = np.linalg.norm(inward, axis=1)*np.linalg.norm(displacement, axis=1)
    if not np.isfinite(scale).all() or (scale <= 0).any():
        raise ValueError('undefined_face_angle')
    direction = np.einsum('ij,ij->i', inward, displacement)/scale
    ratio = np.maximum(v0, v1)/np.minimum(v0, v1)
    if not np.isfinite(direction).all() or not np.isfinite(ratio).all():
        raise ValueError('invalid_neighbor_geometry')
    return np.degrees(np.arccos(np.clip(direction, -1., 1.))), ratio


def wall_geometry(mesh, owners, others, span, centers, volumes):
    """Aggregate wall normal and worst internal face metrics for each first-layer cell."""
    count = len(centers)
    points = read_cell_field(mesh['nodes/coords'])
    vectors = np.zeros((count, 3))
    areas = np.zeros(count)
    ids = np.unique(owners[span])
    on_wall = np.zeros(count, dtype=bool)
    on_wall[ids] = True
    angle = np.full(count, -np.inf)
    ratio = np.full(count, -np.inf)
    for block, first, _, _, _, normal in _face_fans(points, mesh['faces/nodes'], len(owners)):
        a, b = owners[block], others[block]
        selected = (b >= 0) & (on_wall[a] | on_wall[b])
        area_vectors = np.add.reduceat(normal, first, axis=0)*.5
        if selected.any():
            u, v = a[selected], b[selected]
            theta, expansion = face_metrics(area_vectors[selected], centers[u]-centers[v], volumes[u], volumes[v])
            for indices in (u, v):
                np.maximum.at(angle, indices, theta)
                np.maximum.at(ratio, indices, expansion)
        if block.start < span.stop and block.stop > span.start:
            start, end = max(span.start, block.start), min(span.stop, block.stop)
            projected = area_vectors[start-block.start:end-block.start]
            np.add.at(vectors, owners[start:end], projected)
            np.add.at(areas, owners[start:end], np.linalg.norm(projected, axis=1))
    lengths = np.linalg.norm(vectors[ids], axis=1)
    if (not np.isfinite(lengths).all() or not np.isfinite(areas[ids]).all()
            or np.any(lengths <= np.sqrt(np.finfo(float).eps)*areas[ids])):
        raise ValueError('invalid_wall_face_normal')
    vectors[ids] /= lengths[:, None]
    if not np.isfinite(angle[ids]).all() or not np.isfinite(ratio[ids]).all():
        raise ValueError('missing_wall_interior_neighbor')
    return ids, vectors, areas, dict(max_neighbor_face_angle_deg=angle, max_neighbor_volume_ratio=ratio)


def components(selected, owners, others):
    """Component counts on the induced subgraph of selected cells, using shared internal faces."""
    if selected.dtype.kind != 'b' or selected.ndim != 1:
        raise ValueError('expected_cell_mask')
    connected = (others >= 0) & selected[owners] & selected[others]
    neighbors = {int(i): set() for i in np.flatnonzero(selected)}
    for u, v in zip(owners[connected].tolist(), others[connected].tolist(), strict=True):
        neighbors[u].add(v)
        neighbors[v].add(u)
    sizes = []
    while neighbors:
        _, stack = neighbors.popitem()
        size = 1
        while stack:
            cell = stack.pop()
            if cell in neighbors:
                stack.update(neighbors.pop(cell))
                size += 1
        sizes.append(size)
    return dict(cells=sum(sizes), components=len(sizes), singletons=sizes.count(1),
                largest_cells=max(sizes) if sizes else None, top_five=sorted(sizes, reverse=True)[:5])

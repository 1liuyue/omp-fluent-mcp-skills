"""Strict membership of sample points in planar convex CFF polyhedra."""
import numpy as np


def _clearance(cell, xyz):
    """Distance to supporting face planes, only for convex cells with planar faces."""
    vertices = np.asarray(cell.points, dtype=float)
    if cell.n_faces < 4 or not np.isfinite(vertices).all():
        raise ValueError("invalid_probe_cell")
    scale = np.linalg.norm(np.ptp(vertices, axis=0))
    eps = 128 * np.finfo(float).eps * max(scale, np.abs(vertices).max())
    distances = []
    for i in range(cell.n_faces):
        face = np.asarray(cell.get_face(i).points, dtype=float)
        edges = face - face[0]
        normal = np.cross(edges[:-1], edges[1:]).sum(axis=0)
        length = np.linalg.norm(normal)
        if not np.isfinite(length) or length <= eps * scale:
            raise ValueError("degenerate_probe_face")
        normal /= length
        offsets = (vertices - face[0]) @ normal
        if np.max(np.abs(edges @ normal)) > eps or (offsets.min() < -eps and offsets.max() > eps):
            raise ValueError("nonplanar_or_nonconvex_probe_cell")
        if np.max(np.abs(offsets)) <= eps:
            raise ValueError("flat_probe_cell")
        inward = normal if offsets.max() > eps else -normal
        distances.append(float((xyz - face[0]) @ inward))
    if not np.isfinite(distances).all():
        raise ValueError("ambiguous_probe_location")
    return 0. if abs(min(distances)) <= eps else min(distances)


def containing_cells(grid, xyz):
    """A bounding box can nominate a cell, but never establish point membership."""
    offsets = np.asarray(grid.cell_offsets if hasattr(grid, "cell_offsets") else grid.offset)
    ids = np.asarray(grid.cell_connectivity)
    vertices = np.asarray(grid.points, dtype=float)
    if (offsets.shape != (grid.n_cells+1,) or offsets.dtype.kind not in "iu"
            or not grid.n_cells or offsets[0] != 0 or offsets[-1] != len(ids)
            or np.any(np.diff(offsets.astype(np.int64)) < 4) or ids.ndim != 1 or ids.dtype.kind not in "iu"
            or ids.min() < 0 or ids.max() >= len(vertices) or vertices.shape[1:] != (3,)
            or not np.isfinite(vertices).all()):
        raise ValueError("invalid_probe_connectivity")
    coords = vertices[ids]
    lo = np.minimum.reduceat(coords, offsets[:-1], axis=0)
    hi = np.maximum.reduceat(coords, offsets[:-1], axis=0)
    del coords
    indices, distances = [], []
    for pt in xyz:
        matches = []
        for index in np.flatnonzero(np.all((lo <= pt) & (pt <= hi), axis=1)):
            d = _clearance(grid.get_cell(int(index)), pt)
            if d == 0.:
                raise ValueError("ambiguous_probe_location")
            if d > 0.:
                matches.append((int(index), d))
        if not matches:
            raise ValueError("Probe outside fluid")
        if len(matches) != 1:
            raise ValueError("ambiguous_probe_location")
        indices.append(matches[0][0])
        distances.append(matches[0][1])
    return np.array(indices), distances

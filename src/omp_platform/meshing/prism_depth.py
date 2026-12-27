"""Keep prism layers at a prescribed normal depth even at intersecting CAD walls."""
from collections import defaultdict

import numpy as np


def _columns(connectivity, bases, layers):
    links = defaultdict(set)
    for row in connectivity.reshape(-1, 6):
        for a, b in zip(row[:3], row[3:], strict=True):
            links[int(a)].add(int(b))
            links[int(b)].add(int(a))
    used = set(bases)
    columns = []
    for base in bases:
        node = base
        for _ in range(layers):
            options = links[node] - used
            if len(options) != 1:
                raise ValueError('ambiguous_prism_column')
            node = options.pop()
            used.add(node)
            columns.append(node)
    if used != set(links):
        raise ValueError('incomplete_prism_columns')
    return np.asarray(columns).reshape(len(bases), layers)


def fit_prism_layers(model, walls, ports, offsets):
    """Intersect inward tangent offsets. Keep the shared cap rims in their original planes."""
    tags, xyz, _ = model.mesh.getNodes()
    points = dict(zip(map(int, tags), xyz.reshape(-1, 3), strict=True))
    constraints = defaultdict(list)
    for surface in (t for group in walls.values() for t in group):
        ids, coordinates, _ = model.mesh.getNodes(2, surface, includeBoundary=True, returnParametricCoord=False)
        uv = model.getParametrization(2, surface, coordinates)
        normals = model.getNormal(surface, uv).reshape(-1, 3)
        for node, normal in zip(ids, normals, strict=True):
            constraints[int(node)].append((normal, 1.))
    for _, face, rim in ports.values():
        for curve in rim:
            for node in model.mesh.getNodes(1, curve, includeBoundary=True, returnParametricCoord=False)[0]:
                constraints[int(node)].append((np.asarray(face['outward_normal']), 0.))
    bases = sorted(constraints)
    _, connectivity = model.mesh.getElementsByType(6)
    columns = _columns(connectivity, bases, len(offsets))
    directions = []
    for base, col in zip(bases, columns, strict=True):
        # OCC orientation may change when the solid and its lids are removed.
        previous = points[col[0]]-points[base]
        normals, depths = zip(*constraints[base], strict=True)
        rhs = np.sign(np.asarray(normals) @ previous) * depths
        direction = np.linalg.lstsq(normals, rhs, rcond=1.e-8)[0]
        if (not np.isfinite(direction).all() or not .99999 <= np.linalg.norm(direction) <= 3.
                or np.max(abs(abs(normals @ direction)-depths)) > 1.e-5):
            raise ValueError('incompatible_prism_normals')
        directions.append(direction)
    for base, col, vector in zip(bases, columns, directions, strict=True):
        for tag, offset in zip(col, offsets, strict=True):
            model.mesh.setNode(int(tag), points[base]+vector*offset, [])
    return len(bases)

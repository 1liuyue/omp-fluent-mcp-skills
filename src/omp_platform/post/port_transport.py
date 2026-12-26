"""Diagnostic estimates only. Never add reconstructed fluxes to a solver audit."""
from __future__ import annotations

import numpy as np


def _geometry(points, faces, owner, other, count):
    """Area vectors out of c0 and centroids of polygon faces and 3-D cells."""
    if points.shape[1] != 3 or np.any(owner < 0) or np.any(owner >= count) or np.any(other >= count):
        raise ValueError('requires_conformal_3d_cells')
    sizes = np.fromiter(map(len, faces), dtype=int)
    if np.any(sizes < 3) or len(sizes) != len(owner) or len(owner) != len(other):
        raise ValueError('invalid_face_loops')
    start = sizes.cumsum() - sizes
    index = np.repeat(np.arange(len(faces)), sizes)
    a = points[np.concatenate(faces)]
    b = np.roll(a, -1, axis=0)
    b[start + sizes - 1] = a[start]
    r = (np.add.reduceat(a, start, axis=0) / sizes[:, None])[index]
    tri = -.5 * np.cross(a - r, b - r)
    area = np.add.reduceat(tri, start, axis=0)
    norm2 = (area * area).sum(axis=1)
    if np.any(norm2 <= 0):
        raise ValueError('degenerate_face')
    weight = (tri * area[index]).sum(axis=1)
    centres = np.add.reduceat((a + b + r) * weight[:, None], start, axis=0) / (3 * norm2[:, None])
    volumes = (tri * r).sum(axis=1) / 3
    moments = np.column_stack((volumes, (a + b + r) * (volumes / 4)[:, None]))
    moments = np.add.reduceat(moments, start, axis=0)
    cells = np.zeros((count, 4))
    np.add.at(cells, owner, moments)
    interior = other >= 0
    np.add.at(cells, other[interior], -moments[interior])
    if np.any(cells[:, 0] <= 0) or not np.isfinite(cells).all():
        raise ValueError('invalid_cell_volume')
    return area, centres, cells[:, 1:] / cells[:, :1], cells[:, 0]


def estimate_port_transport(topology, cells, boundary, ports, *, cp, conductivity, turbulent_prandtl):
    """Estimate signed inward conduction and stress work on stationary gas ports.

    Accept face_topology output, cell and face arrays keyed by T/U/V/W, and
    cell MU_LAM/MU_T in SI units. Assumes constant cp and conductivity, scalar
    eddy viscosity and Stokes' hypothesis. Two independent gradient schemes
    quantify sensitivity to reconstruction, without a measured energy defect.
    """
    if not all(np.isfinite(x) and x > 0 for x in (cp, conductivity, turbulent_prandtl)):
        raise ValueError('invalid_transport_coefficients')
    points, faces, zones, owner, other = topology
    values = np.column_stack([cells[k] for k in 'TUVW'])
    surface = np.column_stack([boundary[k] for k in 'TUVW'])
    area, cf, cc, volume = _geometry(points, faces, owner, other, len(values))
    if surface.shape != (len(faces), 4) or not np.isfinite(values).all():
        raise ValueError('invalid_field_coverage')
    adjacent = [[] for _ in values]
    for f, (i, j) in enumerate(zip(owner, other, strict=True)):
        adjacent[i].append((f, j, 1))
        if j >= 0:
            adjacent[j].append((f, i, -1))

    def gradients(i):
        delta, change = [], []
        green_gauss = np.zeros((3, 4))
        for f, j, sign in adjacent[i]:
            if j >= 0:
                x, v = cc[j], values[j]
                di, dj = np.linalg.norm(cf[f] - cc[i]), np.linalg.norm(cf[f] - x)
                vf = (dj * values[i] + di * v) / (di + dj)
            else:
                x, v = cf[f], surface[f]
                vf = v
            delta.append(x - cc[i])
            change.append(v - values[i])
            green_gauss += sign * np.outer(area[f], vf - values[i])
        length = np.linalg.norm(delta, axis=1)[:, None]
        if np.any(length <= 0) or not np.isfinite(change).all():
            raise ValueError('invalid_gradient_sample')
        lsq, _, rank, _ = np.linalg.lstsq(delta / length, change / length, rcond=None)
        if rank != 3:
            raise ValueError('singular_port_stencil')
        return {'least_squares': lsq, 'green_gauss': green_gauss / volume[i]}

    result = {}
    for name in ports:
        span, internal = zones[name]
        if internal or span.start >= span.stop or np.any(other[span] >= 0):
            raise ValueError('expected_boundary_port')
        totals = {}
        for f in range(span.start, span.stop):
            i = owner[f]
            mu, mut = cells['MU_LAM'][i], cells['MU_T'][i]
            if not (np.isfinite(mu) and np.isfinite(mut) and mu > 0 and mut >= 0):
                raise ValueError('invalid_viscosity')
            for method, grad in gradients(i).items():
                velocity = grad[:, 1:].T
                stress = (mu + mut) * (velocity + velocity.T - (2 / 3) * np.trace(velocity) * np.eye(3))
                heat = (conductivity + cp * mut / turbulent_prandtl) * (grad[:, 0] @ area[f])
                work = surface[f, 1:] @ stress @ area[f]
                if not np.isfinite([heat, work]).all():
                    raise ValueError('nonfinite_transport_estimate')
                total = totals.setdefault(method, dict(conduction_w=0., viscous_work_w=0.))
                total['conduction_w'] += float(heat)
                total['viscous_work_w'] += float(work)
        result[name] = totals
    return result

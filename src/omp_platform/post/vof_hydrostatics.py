"""Geometric gravity/pressure balance for a flat two-phase fill. No solver discretization."""
from __future__ import annotations

import numpy as np

from .cff_pair import read_cell_field
from .vof import _face_fans
from ..tx.vof_static import compile_pressure


def positive_mean(depth):
    """Exact triangle mean of max(depth, 0) for linearly varying signed depth."""
    if depth.ndim != 2 or depth.shape[1] != 3 or not np.isfinite(depth).all():
        raise ValueError('invalid_triangle_depth')
    low, mid, high = np.sort(depth, axis=1).T
    result = depth.mean(axis=1)
    result[high <= 0.] = 0.
    # Clip the triangle at depth zero. For a single wet vertex the area
    # fraction is the product of the two intersected edge fractions.
    wet = (high > 0.) & (mid <= 0.)
    h = high[wet]
    result[wet] = (h / 3.) * (h / (h - mid[wet])) * (h / (h - low[wet]))
    dry = (low < 0.) & (mid > 0.)
    h = -low[dry]
    result[dry] += (h / 3.) * (h / (mid[dry] + h)) * (h / (high[dry] + h))
    return result


def submerged_fraction(mesh, volumes, owners, others, axis, level):
    """By divergence, integral of positive depth times inward axial normal is wet volume."""
    nodes = read_cell_field(mesh['nodes/coords']).astype(float)
    wet = np.zeros_like(volumes, dtype=float)
    if (len(owners) != len(others) or axis not in (0, 1, 2) or not np.isfinite(level)
            or not np.isfinite(volumes).all() or not (volumes > 0).all()):
        raise ValueError('invalid_hydrostatic_geometry')
    for span, first, a, b, c, normal in _face_fans(nodes, mesh['faces/nodes'], len(owners)):
        depth = level - np.column_stack((a[:, axis], b[:, axis], c[:, axis]))
        integral = np.add.reduceat(positive_mean(depth) * normal[:, axis], first) * .5
        np.add.at(wet, owners[span], integral)
        other = others[span]
        interior = other >= 0
        np.add.at(wet, other[interior], -integral[interior])
    values = wet / volumes
    if not np.isfinite(values).all() or values.min() < -1.e-7 or values.max() > 1. + 1.e-7:
        raise ValueError('invalid_submerged_fraction')
    return values


def force_comparison(spec, volumes, primary, geometric):
    """Compare prescribed continuum pressure traction with the centroid Patch body force."""
    control = compile_pressure(spec)
    mode = control['pressure_mode']
    if (mode not in ('hydrostatic', 'zero') or not len(volumes) or volumes.ndim != 1
            or primary.shape != volumes.shape or geometric.shape != volumes.shape
            or not np.isfinite(volumes).all() or not (volumes > 0.).all()
            or not ((primary == 0.) | (primary == 1.)).all()
            or not np.isfinite(geometric).all() or geometric.min() < -1.e-7 or geometric.max() > 1. + 1.e-7):
        raise ValueError('invalid_static_fill')
    cut = (geometric > 1.e-7) & (geometric < 1. - 1.e-7)
    gradient = control['gradient_pa_m']
    body = -gradient * primary * volumes
    traction = gradient * geometric * volumes if mode == 'hydrostatic' else np.zeros_like(body)
    imbalance = body + traction
    return dict(scope='offline_analytic_face_pressure_and_centroid_patch', live_solve=False,
                pressure_mode=mode, axis=control['axis'], cut_fraction_tolerance=1.e-7,
                cells=len(volumes), cut_cells=int(cut.sum()),
                cut_primary_cells=int((cut & (primary == 1.)).sum()),
                cut_secondary_cells=int((cut & (primary == 0.)).sum()),
                geometric_primary_volume_m3=float(np.dot(geometric, volumes)),
                patched_primary_volume_m3=float(np.dot(primary, volumes)),
                axial_body_force_n=float(body.sum()), axial_pressure_force_n=float(traction.sum()),
                signed_imbalance_n=float(imbalance.sum()), sum_abs_imbalance_n=float(np.abs(imbalance).sum()),
                cut_sum_abs_imbalance_n=float(np.abs(imbalance[cut]).sum()),
                uncut_sum_abs_imbalance_n=float(np.abs(imbalance[~cut]).sum()))

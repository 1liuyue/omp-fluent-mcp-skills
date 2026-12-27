"""Wall-resolved planar channels from a cyclic, unlabelled polyline and a flow direction."""
from __future__ import annotations

import math
from typing import Literal

import numpy as np
from pydantic import Field, model_validator

from ..tx.spec_fields import _Strict, unit_direction
from .gmsh_volume import write_fluent


class Contour(_Strict):
    unit: Literal['m', 'mm']
    vertices: list[list[float]] = Field(min_length=4)


class FlowRequest(_Strict):
    direction: list[float] = Field(min_length=2, max_length=2)
    density_kg_m3: float = Field(gt=0)
    viscosity_pa_s: float = Field(gt=0)
    velocity_m_s: float = Field(gt=0)
    tap_offset_m: float = Field(gt=0)

    @model_validator(mode='after')
    def oriented(self):
        self.direction = unit_direction(self.direction, 'direction')
        return self


def identify_channel(contour: Contour, request: FlowRequest):
    """Require two transverse ports and two strictly streamwise wall chains.

    The sign of the operating direction, never the ordering of the polygon, selects
    the feed. Work in local SI coordinates with zero at the feed midpoint.
    """
    xy = np.asarray(contour.vertices, dtype=float)
    if xy.ndim != 2 or xy.shape[1] != 2:
        raise ValueError('expected_planar_vertices')
    xy *= .001 if contour.unit == 'mm' else 1.
    u, v = request.direction
    basis = np.array([[u, v], [-v, u]])
    projected = (xy - xy[0]) @ basis.T
    x, y = projected.T
    length = float(np.ptp(x))
    if not np.isfinite(projected).all() or not math.isfinite(length) or length <= 0:
        raise ValueError('invalid_channel_extent')
    minimum = x.min()
    x -= minimum
    eps = length * 1.e-10
    ports, walls = [[], []], [[], []]
    for i in range(len(x)):
        j = (i+1) % len(x)
        dx = x[j]-x[i]
        if abs(dx) <= eps:
            end = 0 if max(x[j], x[i]) <= eps else 1
            if min(x[j], x[i]) < end*length-eps or abs(y[j]-y[i]) <= eps:
                raise ValueError('ambiguous_transverse_face')
            ports[end].append((i, j))
        else:
            walls[int(dx < 0)].append((i, j) if dx > 0 else (j, i))
    if any(len(p) != 1 for p in ports):
        raise ValueError('expected_two_distinct_ports')
    middle = float(np.mean(y[list(ports[0][0])]))
    origin = xy[0] + np.array([minimum, middle]) @ basis
    y -= middle
    paths = []
    for edges in walls:
        edges.sort(key=lambda e: x[e[0]])
        if (not edges or edges[0][0] not in ports[0][0] or edges[-1][1] not in ports[1][0]
                or any(a[1] != b[0] for a, b in zip(edges, edges[1:]))):
            raise ValueError('branch_or_folded_wall')
        ids = [edges[0][0]] + [e[1] for e in edges]
        x[ids[0]], x[ids[-1]] = 0., length
        paths.append(ids)
    offset = request.tap_offset_m
    if not eps < offset < (length-eps)/2:
        raise ValueError('invalid_pressure_tap_spacing')
    stations = [0., offset, length-offset, length]
    knots = []
    for s in sorted([*stations, *x.tolist()]):
        if not knots or s-knots[-1] > eps:
            knots.append(s)
    for s in stations:
        knots[min(range(len(knots)), key=lambda i: abs(knots[i]-s))] = s
    paths.sort(key=lambda ids: y[ids[0]])
    lo, hi = [np.interp(knots, x[ids], y[ids]) for ids in paths]
    width = hi-lo
    if not np.isfinite(width).all() or np.min(width) <= eps:
        raise ValueError('crossing_or_closed_channel')
    end_xy = origin + np.array([length, (lo[-1]+hi[-1])*.5]) @ basis
    return dict(length_m=length, width_m=float(width[0]), outlet_width_m=float(width[-1]),
                inlet_center_m=origin.tolist(), outlet_center_m=end_xy.tolist(), basis=basis.tolist(),
                knots_m=knots, lower_m=lo.tolist(), upper_m=hi.tolist(), taps_m=stations[1:3],
                area_m2=float(np.dot(np.diff(knots), (width[:-1]+width[1:])*.5)))


def write_channel_mesh(path, channel, *, transverse, max_cells, stretch=1.1, refinement=1):
    """Body-fitted quads with symmetric tanh grading. Keep all corners and both tap lines."""
    if type(refinement) is not int or refinement < 1 or type(transverse) is not int or transverse < 6:
        raise ValueError('invalid_grid_refinement')
    n = transverse * refinement
    if (type(n) is not int or n < 6 or type(max_cells) is not int or max_cells < n
            or not math.isfinite(stretch) or not 0 < stretch <= 2):
        raise ValueError('invalid_grading_or_budget')
    knots = channel['knots_m']
    widths = np.subtract(channel['upper_m'], channel['lower_m'])
    counts = [refinement*max(1, math.ceil(dx*transverse/(2*min(w0, w1))-1.e-10))
              for dx, w0, w1 in zip(np.diff(knots), widths[:-1], widths[1:], strict=True)]
    nx = sum(counts)
    if nx*n > max_cells:
        raise ValueError('cell_budget_exceeded')
    x = np.concatenate([np.linspace(a, b, c, endpoint=False)
                        for a, b, c in zip(knots[:-1], knots[1:], counts, strict=True)] + [knots[-1:]])
    eta = .5*(1+np.tanh(np.linspace(-stretch, stretch, n+1))/math.tanh(stretch))
    eta[0], eta[-1] = 0., 1.
    lower = np.interp(x, knots, channel['lower_m'])
    heights = np.interp(x, knots, widths)
    y = lower[:, None] + heights[:, None]*eta
    points = np.column_stack((np.repeat(x, n+1), y.ravel()))
    dx = np.diff(x)[:, None]
    dy = np.diff(y, axis=1)
    area = dx * .5 * (dy[:-1] + dy[1:])
    if (not np.isfinite(points).all() or not (area > 0).all()
            or not math.isclose(float(area.sum()), channel['area_m2'], rel_tol=1.e-10)):
        raise ValueError('invalid_channel_cells')
    slope = np.diff(y, axis=0)/dx
    normal_factor = 1/np.hypot(slope[:, [0, -1]], 1.)
    first = np.stack((dy[:-1, [0, -1]], dy[1:, [0, -1]])) * normal_factor
    ratio = np.diff(eta)[1:]/np.diff(eta)[:-1]
    change = float(np.maximum(ratio, 1/ratio).max())
    skew = float(np.arctan(np.abs(slope)).max()*2/math.pi)
    if skew > .8 or change > 1.5:
        raise ValueError('excessive_wall_skew_or_growth')
    faces = {k: [] for k in ('feed', 'discharge', 'walls', 'upstream', 'downstream', 'interior')}
    taps = {}
    for s, name in zip(channel['taps_m'], ('upstream', 'downstream'), strict=True):
        col = int(np.argmin(abs(x-s)))
        if not 0 < col < nx or col in taps or abs(x[col]-s) > channel['length_m']*1.e-10:
            raise ValueError('pressure_tap_not_grid_aligned')
        taps[col] = name
    for i in range(nx):
        for j in range(n):
            c = i*n+j+1
            a = i*(n+1)+j+1
            b = a+n+1
            # Counterclockwise winding around owner c0. Count each interior face only once.
            if not i:
                faces['feed'].append(((a+1, a), c, 0))
            if not j:
                faces['walls'].append(((a, b), c, 0))
            end = i+1 == nx
            faces['discharge' if end else taps.get(i+1, 'interior')].append(((b, b+1), c, 0 if end else c+n))
            top = j+1 == n
            faces['walls' if top else 'interior'].append(((b+1, a+1), c, 0 if top else c+1))
    kinds = dict(feed='velocity-inlet', discharge='pressure-outlet', walls='wall', upstream='interior',
                 downstream='interior', interior='interior')
    if any(len(faces[k]) != n for k in ('feed', 'discharge', 'upstream', 'downstream')):
        raise ValueError('incomplete_transverse_sections')
    write_fluent(path, [('passage', 'fluid', points, [3]*(nx*n))], faces, kinds)
    return dict(nx=nx, ny=n, cell_count=nx*n, stretch=stretch, tap_columns=list(taps), min_area_m2=float(area.min()),
                wall_first_normal_min_m=float(first.min()), wall_first_normal_max_m=float(first.max()),
                max_layer_ratio=change, max_equiangle_skew=skew, area_m2=float(area.sum()),
                tap_widths_m=[float(heights[i]) for i in taps])

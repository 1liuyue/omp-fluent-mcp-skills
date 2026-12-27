"""Structured sweep of straight leads and a circular bend with shared interface nodes."""
from collections import defaultdict
import math

import numpy as np
from scipy.optimize import brentq

from ..geometry.bend import BendFrame
from .gmsh_volume import write_fluent


def _grade(frame, radial, span, height):
    halves = [(frame.depth_m/2, radial//2), (frame.width_m/2, span//2)]

    def spacing(g):
        return [size / math.fsum(g**i for i in range(n)) for size, n in halves]

    # Govern both wall pairs with the larger first spacing. Keep one growth ratio.
    if not math.isfinite(height) or not max(spacing(1.5)) <= height <= max(spacing(1.)):
        raise ValueError("bend_growth_out_of_bounds")
    growth = brentq(lambda g: max(spacing(g))-height, 1., 1.5, xtol=1.e-15)
    axes = []
    for (size, n), first in zip(halves, spacing(growth), strict=True):
        edge = size - np.r_[0., np.cumsum(first * growth**np.arange(n-1))]
        axis = np.r_[-edge, 0., edge[::-1]]
        if np.any(np.diff(axis) <= 0):
            raise ValueError("collapsed_bend_layer")
        axes.append(axis)
    return axes, growth


def _faces(nx, ny, nz, reverse):
    groups = defaultdict(list)
    stride, plane = nz+1, (ny+1)*(nz+1)
    # Each ring points into the owner. Emit shared faces once, on the lower side.
    templates = [(plane, ny*nz, (0, stride, stride+1, 1)),
                 (stride, nz, (0, 1, plane+1, plane)),
                 (1, 1, (0, plane, plane+stride, stride))]
    for i, j, k in np.ndindex(nx, ny, nz):
        base = 1 + i*plane + j*stride + k
        owner = 1 + (i*ny+j)*nz + k
        for axis, (pos, limit, template) in enumerate(zip((i,j,k), (nx,ny,nz), templates, strict=True)):
            shift, previous, ring = template
            face = tuple(base+d for d in ring)
            if reverse:
                face = face[::-1]
            if pos:
                groups["interior"].append((face, owner, owner-previous))
            else:
                groups["walls" if axis else "feed"].append((face, owner, 0))
            if pos == limit-1:
                high = tuple(v+shift for v in reversed(face))
                groups["walls" if axis else "discharge"].append((high, owner, 0))
    return groups


def sweep_bend(path, *, frame: BendFrame, radial_cells, span_cells, upstream_cells, arc_cells,
               downstream_cells, first_height_m, max_cells):
    frame = BendFrame.model_validate(frame.model_dump())
    ny, nz = radial_cells, span_cells
    sections = (upstream_cells, arc_cells, downstream_cells)
    if (any(type(n) is not int or n <= 0 for n in (*sections, ny, nz, max_cells))
            or any(n % 2 or not 4 <= n <= 1024 for n in (ny,nz))
            or not frame.upstream_m or not frame.downstream_m or frame.turn_deg/arc_cells >= 90):
        raise ValueError("invalid_bend_counts_or_leads")
    nx = sum(sections)
    count = nx*ny*nz
    if count > max_cells:
        raise ValueError("cell_budget_exceeded")
    (radial, span), growth = _grade(frame, ny, nz, first_height_m)
    stations = [(0., x) for x in np.linspace(-frame.upstream_m, 0, upstream_cells+1)]
    stations.extend((a, 0.) for a in np.linspace(0, frame.turn_deg, arc_cells+1)[1:])
    stations.extend((frame.turn_deg, x) for x in np.linspace(0, frame.downstream_m, downstream_cells+1)[1:])
    xyz = np.empty((nx+1,ny+1,nz+1,3))
    area = frame.width_m*frame.depth_m
    ports = {}
    for i, station in enumerate(stations):
        center, axes = frame.section(*station)
        xyz[i] = center + radial[:,None,None]*axes["radial"] + span[:,None]*axes["span"]
        if i in (0,nx):
            normal = axes["axial"] if i else -axes["axial"]
            ports["discharge" if i else "feed"] = dict(centroid_m=center.tolist(),
                    outward_normal=normal.tolist(), area_m2=area)
    orientation = np.linalg.det([frame.initial_tangent, frame.initial_outward, frame.positive_span])
    angle = math.radians(frame.turn_deg)
    lead = frame.upstream_m + frame.downstream_m
    volume = area*(lead + frame.center_radius_m*arc_cells*math.sin(angle/arc_cells))
    if (not np.isfinite(xyz).all() or not 0 < volume < math.inf
            or any(np.any(np.all(np.diff(xyz, axis=i)==0, axis=-1)) for i in range(3))):
        raise ValueError("degenerate_bend")
    groups = _faces(nx, ny, nz, orientation < 0)
    conditions = dict(interior="interior", feed="velocity-inlet", discharge="pressure-outlet", walls="wall")
    write_fluent(path, [("passage", "fluid", xyz.reshape(-1,3), [4]*count)], groups, conditions)
    return dict(bend=frame.model_dump(), ports=ports, cell_count=count, hexahedra=count,
                axial_cells=list(sections), radial_cells=ny, span_cells=nz, growth=growth,
                first_height_m=first_height_m, radial_height_m=float(radial[1]-radial[0]),
                span_height_m=float(span[1]-span[0]), volume_m3=volume,
                continuous_volume_m3=area*(lead+frame.center_radius_m*angle),
                faces={k:len(v) for k,v in groups.items()})

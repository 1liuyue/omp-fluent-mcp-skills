"""Replay the exported hex lattice and measure its geometry independently of the sweep."""
import math

import numpy as np

from ..geometry.bend import BendFrame
from .network_exterior import read_single_region


class _Incidence:
    """A face is legal only between the two logical neighbours sharing its four corners."""

    def __init__(self, cells, shape, sign):
        self.shape = shape
        self.sign = sign
        self.mask = bytearray(len(cells))
        self.counts = dict.fromkeys((2, 3, 5, 10), 0)

    def face(self, kind, ring, owner, other):
        nx, ny, nz = self.shape
        if len(ring) != 4:
            raise ValueError("expected_quadrilateral")
        start = ring.index(min(ring))
        a, b, c, d = ring[start:] + ring[:start]
        steps = ((ny+1)*(nz+1), nz+1, 1)
        if c-a != b+d-2*a or b-a not in steps or d-a not in steps:
            raise ValueError("wrong_lattice_corners")
        u, v = steps.index(b-a), steps.index(d-a)
        axis = 3-u-v
        direction = self.sign * (1 if (v-u)%3 == 1 else -1)
        i, rest = divmod(a-1, steps[0])
        j, k = divmod(rest, steps[1])
        pos = (i, j, k)
        if any(pos[l] >= self.shape[l] for l in (u,v)):
            raise ValueError("wrapped_lattice_face")
        low = 1+(i*ny+j)*nz+k
        high = low-(ny*nz,nz,1)[axis]
        first = low if pos[axis] < self.shape[axis] else 0
        second = high if pos[axis] else 0
        expected = (first, second) if direction > 0 else (second, first)
        role = 2 if other else (3 if axis else (10 if first else 5))
        if (owner, other) != expected or role != kind:
            raise ValueError("wrong_hex_ownership_or_winding")
        for cell, side in ((owner, direction), (other, -direction)):
            if cell:
                bit = 1 << (2*axis + (side < 0))
                if self.mask[cell-1] & bit:
                    raise ValueError("duplicate_hex_face")
                self.mask[cell-1] |= bit
        self.counts[kind] += 1


def _measure(xyz, sign):
    # For this planar-sided sweep the Jacobian is affine across the radius.
    # The corner mean equals the exact integral over the reference unit cube.
    dx, dy, dz = (np.diff(xyz, axis=i) for i in range(3))
    volumes = np.zeros(tuple(s-1 for s in xyz.shape[:3]))
    least = math.inf
    for i, j, k in np.ndindex(2, 2, 2):
        a, b, c = (slice(-1) if p == 0 else slice(1, None) for p in (i,j,k))
        cross = np.cross(dy[a,:,c], dz[a,b,:])
        jac = sign*np.einsum("...k,...k->...", dx[:,b,c], cross)
        if not np.isfinite(jac).all() or not np.all(jac > 0):
            raise ValueError("nonpositive_hex_jacobian")
        least = min(least, float(jac.min()))
        volumes += jac/8
    closure = np.zeros((*volumes.shape,3))
    for i in range(3):
        plane = np.moveaxis(xyz, i, 0)
        vector = np.cross(plane[:,1:,1:]-plane[:,:-1,:-1], plane[:,:-1,1:]-plane[:,1:,:-1])/2
        closure += (-1)**i * np.moveaxis(np.diff(vector, axis=0), 0, i)
    residual = float(np.linalg.norm(closure, axis=-1).max())
    if residual > 1.e-9*least**(2/3):
        raise ValueError("unclosed_hex_faces")
    return dict(volume_m3=float(volumes.sum()), minimum_volume_m3=float(volumes.min()),
                min_corner_jacobian_m3=least, max_face_closure_m2=residual)


def audit_bend(path, grid):
    frame = BendFrame.model_validate(grid["bend"])
    up, arc, down = grid["axial_cells"]
    nx, ny, nz = up+arc+down, grid["radial_cells"], grid["span_cells"]
    if (any(type(n) is not int or n < 1 for n in (up,arc,down,ny,nz)) or ny%2 or nz%2
            or min(ny,nz) < 4 or max(ny,nz) > 1024 or frame.turn_deg/arc >= 90
            or not frame.upstream_m or not frame.downstream_m
            or grid["cell_count"] != nx*ny*nz or grid["hexahedra"] != nx*ny*nz):
        raise ValueError("wrong_bend_layout")
    if (not 1 <= grid["growth"] <= 1.5 or set(grid["ports"]) != {"feed","discharge"}
            or not math.isclose(max(grid["radial_height_m"],grid["span_height_m"]),
                                grid["first_height_m"], rel_tol=1.e-9)):
        raise ValueError("incorrect_bend_grading_or_roles")
    t, n, z = map(np.asarray, (frame.initial_tangent, frame.initial_outward, frame.positive_span))
    sign = 1 if np.dot(np.cross(t,n),z)>0 else -1
    with path.open(encoding="ascii") as stream:
        points, groups, topology = read_single_region(
            stream, grid, {"4":nx*ny*nz}, {"feed":"velocity-inlet","discharge":"pressure-outlet"},
            lambda types: _Incidence(types, (nx,ny,nz), sign))
    if (topology.mask.count(63) != nx*ny*nz or len(points) != (nx+1)*(ny+1)*(nz+1)
            or grid["faces"] != dict(interior=topology.counts[2], **{k:len(v) for k,v in groups.items()})):
        raise ValueError("incomplete_hex_lattice")
    xyz = points.reshape(nx+1,ny+1,nz+1,3)
    result = _measure(xyz, sign)
    radial, span = [], []
    for key, line, size, count, target in (
            ("radial_height_m", xyz[0,:,0], frame.depth_m, ny, radial),
            ("span_height_m", xyz[0,0], frame.width_m, nz, span)):
        steps = np.linalg.norm(np.diff(line, axis=0), axis=1)
        expected = grid[key] * grid["growth"]**np.arange(count//2)
        if (not np.allclose(steps, np.r_[expected,expected[::-1]], atol=0, rtol=1.e-9)
                or not math.isclose(steps.sum(), size, rel_tol=1.e-10)):
            raise ValueError("incorrect_bend_grading")
        target.extend(np.r_[0.,np.cumsum(steps)]-size/2)
    angle = math.radians(frame.turn_deg)
    origin = np.asarray(frame.start_center_m)
    for i, plane in enumerate(xyz):
        a = angle*min(arc,max(i-up,0))/arc
        offset = min(i-up,0)*frame.upstream_m/up + max(i-up-arc,0)*frame.downstream_m/down
        outward = math.cos(a)*n + math.sin(a)*t
        tangent = math.cos(a)*t - math.sin(a)*n
        center = origin + frame.center_radius_m*(outward-n) + offset*tangent
        local = (plane-center) @ np.array([tangent,outward,z]).T
        if (np.max(abs(local[...,0])) > 1.e-11 or np.max(abs(local[...,1]-np.array(radial)[:,None])) > 1.e-11
                or np.max(abs(local[...,2]-span)) > 1.e-11):
            raise ValueError("incorrect_bend_section")
        if i in (0,nx):
            name = "discharge" if i else "feed"
            corners = points[np.asarray(groups[name])-1]
            vectors = np.cross(corners[:,3]-corners[:,1], corners[:,2]-corners[:,0])/2
            normal = tangent if i else -tangent
            cap = grid["ports"][name]
            if (not np.allclose(vectors.sum(axis=0), normal*frame.depth_m*frame.width_m, atol=1.e-14, rtol=1.e-10)
                    or not np.allclose(cap["outward_normal"], normal, atol=1.e-12, rtol=0)
                    or not np.allclose(cap["centroid_m"], center, atol=1.e-11, rtol=0)
                    or not math.isclose(cap["area_m2"], frame.depth_m*frame.width_m, rel_tol=1.e-10)):
                raise ValueError("incorrect_bend_port")
    theory = frame.width_m*frame.depth_m*(frame.upstream_m+frame.downstream_m
                                           + frame.center_radius_m*arc*math.sin(angle/arc))
    continuous = frame.width_m*frame.depth_m*(frame.upstream_m+frame.downstream_m + frame.center_radius_m*angle)
    if not math.isclose(grid["continuous_volume_m3"], continuous, rel_tol=1.e-12):
        raise ValueError("wrong_analytic_volume")
    if any(not math.isclose(v, theory, rel_tol=1.e-10) for v in (result["volume_m3"], grid["volume_m3"])):
        raise ValueError("wrong_bend_volume")
    return dict(result, nodes=len(points), bounds_m=[points.min(axis=0).tolist(),points.max(axis=0).tolist()],
                h_m=(result["volume_m3"]/grid["cell_count"])**(1/3))

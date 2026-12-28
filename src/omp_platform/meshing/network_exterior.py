"""Audit the SI exterior of the platform's own single-region Fluent ASCII meshes."""
from __future__ import annotations

from collections import Counter, defaultdict
import math
import re

import numpy as np

from .prism_columns import PrismColumns


def read_single_region(stream, grid, expected_types, roles, visitor):
    """Validate common Fluent ASCII records, then dispatch each face to a topology audit."""
    if stream.readline().strip() != "(2 3)":
        raise ValueError("expected_3d_fluent_mesh")
    counts = []
    for code, dim in ((10,3), (12,0), (13,0)):
        line = stream.readline().strip()
        match = re.fullmatch(rf"\({code} \(0 1 ([0-9a-f]+) 0 {dim}\)\)", line)
        if not match:
            raise ValueError("invalid_mesh_count")
        counts.append(int(match[1], 16))
    nodes, cells, faces = counts
    if (cells != grid["cell_count"] or not 3 < nodes <= (8 if "4" in expected_types else 6)*cells or
            stream.readline().strip() != f"(10 (1 1 {nodes:x} 1 3) ("):
        raise ValueError("unexpected_mesh_counts")
    points = np.loadtxt(stream, max_rows=nodes)
    if points.shape != (nodes, 3) or not np.isfinite(points).all() or stream.readline().strip() != "))":
        raise ValueError("invalid_mesh_points")
    if stream.readline().strip() != f"(12 (10 1 {cells:x} 1 0) (":
        raise ValueError("unexpected_cell_zone")
    types = stream.readline().split()
    if (len(types) != cells or Counter(types) != Counter(expected_types)
            or stream.readline().strip() != "))"):
        raise ValueError("unexpected_cell_types")
    columns = visitor(types)
    boundary = {}
    seen = set()
    total = 0
    while total < faces:
        match = re.fullmatch(r"\(13 \(([0-9a-f]+) ([0-9a-f]+) ([0-9a-f]+) ([0-9a-f]+) 0\) \(",
                             stream.readline().strip())
        if not match:
            raise ValueError("invalid_face_zone")
        zone, start, end, kind = (int(x, 16) for x in match.groups())
        if start != total+1 or not start <= end <= faces or zone in seen | {16} or kind not in (2, 3, 5, 10):
            raise ValueError("invalid_face_range")
        total = end
        seen.add(zone)
        rings = []
        for _ in range(start, end+1):
            line = stream.readline()
            n, *ring, owner, other = (int(x, 16) for x in line.split())
            if (len(ring) != n or n not in (3, 4) or len(set(ring)) != n
                    or not 0 < min(ring) <= max(ring) <= nodes or not 0 < owner <= cells
                    or not 0 <= other <= cells or owner == other or (kind == 2) != bool(other)):
                raise ValueError("invalid_mesh_face")
            columns.face(kind, ring, owner, other)
            if kind != 2:
                rings.append(ring)
        if stream.readline().strip() != "))":
            raise ValueError("missing_face_closure")
        if rings:
            boundary[zone] = (kind, rings)
    names = {}
    labels = set()
    for line in stream:
        match = re.fullmatch(r"\(45 \((\d+) (\S+) ([^)]*)\)\(\)\)", line.strip())
        if not match:
            raise ValueError("invalid_zone_label")
        zone = int(match[1])
        if zone in labels:
            raise ValueError("duplicate_zone_label")
        labels.add(zone)
        if zone == 16:
            if match[2] != "fluid":
                raise ValueError("unexpected_cell_role")
        elif zone in seen and zone not in boundary:
            if match[2] != "interior":
                raise ValueError("unexpected_interior_role")
        elif zone not in boundary:
            raise ValueError("unexpected_zone_label")
        if zone in boundary:
            kind, rings = boundary.pop(zone)
            name = match[3]
            expected = "wall" if name == "walls" else roles.get(name)
            if (name in names or match[2] != expected
                    or {3:"wall", 5:"pressure-outlet", 10:"velocity-inlet"}[kind] != match[2]):
                raise ValueError("unexpected_boundary_role")
            names[name] = rings
    if boundary or set(names) != {"walls", *roles} or labels != seen | {16}:
        raise ValueError("incomplete_boundary_coverage")
    return points, names, columns


class NetworkTopology(PrismColumns):
    def __init__(self, types):
        super().__init__(types)
        self.triangles = np.zeros((len(types)+1, 4, 3), dtype=np.int64)
        self.interfaces = []
        self.prism_faces = defaultdict(list)
        self.interior = 0

    def face(self, kind, nodes, owner, other):
        super().face(kind, nodes, owner, other)
        if kind == 2:
            self.interior += 1
            if not self.prisms[owner] and not self.prisms[other]:
                self.interfaces.append((owner, other))
        if self.prisms[owner] or self.prisms[other]:
            self.prism_faces[len(nodes)].append(nodes)

    def _add(self, cell, other, nodes):
        super()._add(cell, other, nodes)
        if not self.prisms[cell]:
            slot = self.counts[cell]
            if slot >= 4:
                raise ValueError("extra_tetrahedron_face")
            self.triangles[cell, slot] = nodes
            self.counts[cell] += 1

    def core(self, xyz):
        ids = np.flatnonzero(~self.prisms[1:]) + 1
        faces = self.triangles[ids] - 1
        # Each node must appear three times and each face must omit a different vertex.
        rows = np.sort(faces.reshape(-1, 12), axis=1).reshape(-1, 4, 3)
        vertices = rows[:, :, 0]
        missing = vertices.sum(axis=1)[:, None] - faces.sum(axis=2)
        if (not len(ids) or np.any(faces < 0) or not np.all(rows == vertices[:, :, None])
                or np.any(np.diff(vertices, axis=1) <= 0) or not np.array_equal(np.sort(missing), vertices)
                or np.any(missing[:, :, None] == faces)):
            raise ValueError("incomplete_tetrahedron")
        a, b, c = np.moveaxis(xyz[faces], 2, 0)
        det = np.einsum("ijk,ijk->ij", np.cross(b-a, c-a), xyz[missing]-a)
        if not np.all(np.isfinite(det) & (det > 0)):
            raise ValueError("inverted_tetrahedron_face")
        cells = np.column_stack((faces[:, 0], missing[:, 0]))
        pairs = np.searchsorted(ids, np.asarray(self.interfaces, dtype=int).reshape(-1, 2))
        return cells, pairs


def _core_minimum(xyz, cells, grid):
    """Screen the actual exported coordinates without rounding the acceptance comparison."""
    from .gmsh_regional import _equivolume_ratio

    quality = grid.get("core_repair",grid["core_quality"])
    if not len(cells) or len(cells) != grid["tets"] or quality["target"] != .16:
        raise ValueError("invalid_core_screen")
    minimum = min(float(_equivolume_ratio(xyz[cells[i:i+16384]]).min()) for i in range(0,len(cells),16384))
    if (minimum < .16 or type(quality["below_target_after"]) is not int or quality["below_target_after"] != 0
            or not math.isclose(minimum,quality["min_after"],rel_tol=1.e-9)):
        raise ValueError("unresolved_core_quality")
    return minimum


def _exterior(stream, grid, require_core):
    roles = {name: port["kind"] for name, port in grid["geometry"]["ports"].items()}
    types = {"2":grid["tets"], "6":grid["prisms"]}
    visitor = NetworkTopology if require_core else PrismColumns
    points, names, columns = read_single_region(stream, grid, types, roles, visitor)
    stacks = columns.measure(points, grid["layer_offsets_m"])
    return points, names, stacks, columns


def check_partitions(rows, expected, cores):
    if type(cores) is not int or cores < 1 or not isinstance(rows,dict) or rows.keys() != expected.keys():
        raise ValueError("unmatched_zones")
    for name, (kind, count) in expected.items():
        row = rows[name]
        parts = row["partitions"]
        if (row["kind"] != kind or type(row["count"]) is not int or row["count"] != count
                or not isinstance(parts, list) or len(parts) != cores
                or (kind == "fluid" and 0 in parts)
                or any(type(n) is not int or n < 0 for n in parts) or sum(parts) != count):
            raise ValueError("inconsistent_native_partition")


def check_inventory(inventory, cores, xyz, groups, grid, volume):
    """Cross-check native zone inventories against an independently read mixed mesh."""
    check_partitions(inventory["cells"],{"passage":("fluid",grid["cell_count"])},cores)
    roles = {name:p["kind"] for name,p in grid["geometry"]["ports"].items()}
    roles["walls"] = "wall"
    expected = {k:(roles[k],len(rows)) for k,rows in groups.items()}
    remaining = 4*grid["tets"]+5*grid["prisms"]-sum(len(rows) for rows in groups.values())
    if remaining < 0 or remaining%2:
        raise ValueError("invalid_internal_face_count")
    expected["interior"] = ("interior",remaining//2)
    check_partitions(inventory["faces"],expected,cores)
    bounds = np.asarray(inventory["bounds_m"])
    total = inventory["total_volume_m3"]
    if (bounds.shape != (2,3) or bounds.dtype.kind not in "iuf"
            or not np.allclose(bounds,[xyz.min(axis=0),xyz.max(axis=0)],rtol=1.e-6,atol=1.e-10)
            or type(total) not in (float,int) or not math.isclose(total,volume,rel_tol=1.e-6)):
        raise ValueError("inconsistent_native_extent_or_volume")


def audit_network_exterior(path, grid, *, native=None, require_core=False):
    """Check wall neighbours, polygonal port areas and enclosed volume before solving."""
    with path.open(encoding="ascii") as stream:
        xyz, groups, stacks, topology = _exterior(stream, grid, require_core)
    result = measure_exterior(xyz, groups, stacks, grid)
    if require_core:
        cells,_ = topology.core(xyz)
        result["minimum_core_volume_ratio"] = _core_minimum(xyz,cells,grid)
    if native is not None and "inventory" in native["native_check"]:
        check_inventory(native["native_check"]["inventory"],native["requested_cores"],
                        xyz,groups,grid,result["volume_m3"])
    return result


def measure_exterior(xyz, groups, stacks, grid):
    origin = xyz.mean(axis=0)
    volumes, ports = [], {}
    for name, rings in groups.items():
        triangles = [r[:3] for r in rings] + [[r[0], r[2], r[3]] for r in rings if len(r) == 4]
        pts = xyz[np.array(triangles)-1]
        a, b, c = (pts[:, i, :] for i in range(3))
        vectors = .5*np.cross(c-a, b-a)  # Fluent c0 winding points inward.
        volumes.append(float(np.einsum("ij,ij->", a-origin, vectors)/3))
        if name == "walls":
            if len(rings)*len(grid["layer_offsets_m"]) != grid["prisms"]:
                raise ValueError("incomplete_prism_stack")
            continue
        ref = grid["geometry"]["ports"][name]
        normal = np.array(ref["outward_normal"])
        center = np.array(ref["centroid_m"])
        weights = vectors @ normal
        area = float(weights.sum())
        if np.any(weights <= 0) or np.max(abs((pts-center) @ normal)) > 1e-7:
            raise ValueError("wrong_port_plane_or_direction")
        centroid = np.average(pts.mean(axis=1), weights=weights, axis=0)
        error = abs(area/ref["area_m2"]-1)
        if not error <= .05 or np.linalg.norm(centroid-center) > .01*math.sqrt(area):
            raise ValueError("wrong_port_area_or_centroid")
        ports[name] = dict(area_m2=area, relative_error=error)
    volume = math.fsum(volumes)
    if not math.isfinite(volume) or volume <= 0:
        raise ValueError("invalid_discrete_volume")
    return dict(volume_m3=volume, port_areas=ports, wall_faces=len(groups["walls"]), prism_columns=stacks)

"""Audit the SI exterior of the platform's own single-region Fluent ASCII meshes."""
from __future__ import annotations

from collections import Counter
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


def _exterior(stream, grid):
    roles = {name: port["kind"] for name, port in grid["geometry"]["ports"].items()}
    types = {"2":grid["tets"], "6":grid["prisms"]}
    points, names, columns = read_single_region(stream, grid, types, roles, PrismColumns)
    return points, names, columns.measure(points, grid["layer_offsets_m"])


def audit_network_exterior(path, grid):
    """Check wall neighbours, polygonal port areas and enclosed volume before solving."""
    with path.open(encoding="ascii") as stream:
        xyz, groups, stacks = _exterior(stream, grid)
    return measure_exterior(xyz, groups, stacks, grid)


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

"""Rebind signed surfaces by SI measurements, contour and normal, never by tag."""
from collections import defaultdict
import math

import numpy as np

from ..geometry._domain_candidates import port_match
from ..geometry.domain_io import require

norm = np.linalg.norm


def exact_bounds(occ, volume, bounds):
    # OCC's cached AABB includes shape tolerances and may overbound rotated
    # curves. Measure six supporting planes with temporary disjoint boxes.
    lo, hi = np.asarray(bounds)
    span = norm(hi-lo)
    result = []
    for side in (-1, 1):
        row = []
        for axis in range(3):
            start = lo - span
            widths = hi-lo+2*span
            start[axis] = lo[axis]-2*span if side < 0 else hi[axis]+span
            widths[axis] = span
            box = occ.addBox(*start, *widths)
            distance, *coords = occ.getDistance(3, volume, 3, box)
            require(distance > 0, "missing_support_plane")
            row.append(coords[axis])
            occ.remove([(3, box)], recursive=True)
        result.append(row)
    return result


def contour(model, tag, face, tol):
    available = {e for _, e in model.getBoundary([(2, tag)], combined=False, oriented=False)
                 if model.occ.getMass(1, e) > 1e-13}
    for edge in face["edges"]:
        matches = []
        for e in available:
            if (abs(model.occ.getMass(1, e)/edge["length_m"]-1) > 1e-6 or
                    math.dist(model.occ.getCenterOfMass(1, e), edge["centroid_m"]) > tol):
                continue
            pts = np.asarray(edge["samples_m"])
            projected, _ = model.getClosestPoint(1, e, pts.ravel())
            if norm(projected.reshape(-1, 3)-pts, axis=1).max() <= tol:
                matches.append(e)
        require(len(matches) == 1, "unverified_occ_contour")
        available.remove(matches[0])
    require(not available, "extra_occ_edges")


def load_occ(model, path, binding):
    occ = model.occ
    cad = binding["cad"]
    choice = binding["selection"]
    tol = max(1e-9, 1e-7 * math.dist(*cad["bbox_m"]))
    dimtags = occ.importShapes(str(path))
    require(len(dimtags) == 1 and dimtags[0][0] == 3, "expected_single_occ_volume")
    volume = dimtags[0][1]
    bounds = exact_bounds(occ, volume, cad["bbox_m"])
    occ.synchronize()
    mass = occ.getMass(3, volume)
    center = occ.getCenterOfMass(3, volume)
    require(abs(mass/cad["volume_m3"]-1) <= 1e-6 and math.dist(center, cad["centroid_m"]) <= tol
            and all(math.dist(a, b) <= tol for a, b in zip(bounds, cad["bbox_m"])), "occ_scale_mismatch")
    require(model.isInside(3, volume, choice["candidate_point_m"]) == 1
            and not any(model.isInside(3, volume, pt) for pt in cad["obstacle_points_m"]), "occ_space_mismatch")
    tags = {tag for _, tag in model.getBoundary([(3, volume)], oriented=False)}
    require(len(tags) == len(model.getEntities(2)) == len(cad["faces"]), "incomplete_occ_boundary")
    physical = defaultdict(list)
    faces = {}
    ports = defaultdict(list)
    for face in cad["faces"]:
        candidates = [t for t in tags if model.getType(2, t) == face["surface"]
                      and abs(occ.getMass(2, t)/face["area_m2"]-1) <= 1e-6
                      and math.dist(occ.getCenterOfMass(2, t), face["centroid_m"]) <= tol]
        require(len(candidates) == 1, "ambiguous_occ_surface")
        tag, = candidates
        tags.remove(tag)
        contour(model, tag, face, tol)
        name = binding["mapping"][face["source_face"]]
        faces[tag] = face
        physical[name].append(tag)
        if face["planar"]:
            normal = model.getNormal(tag, [0., 0.])
            require(normal @ face["outward_normal"] >= 1-1e-8, "occ_normal_mismatch")
            if face["kind"] == "opening":
                ports[name].append((occ.getMass(2, tag), occ.getCenterOfMass(2, tag), normal))
    if ports:
        measured = []
        for name, parts in ports.items():
            areas, centers, normals = zip(*parts)
            measured.append(dict(id=name, planar=True, surface="Plane", area_m2=sum(areas),
                                 centroid_m=np.average(centers, weights=areas, axis=0).tolist(),
                                 outward_normal=normals[0].tolist()))
        rules = {n: {k: v for k, v in p["selector"].items() if k != "id"} for n, p in choice["ports"].items()}
        require(port_match(measured, rules)["bindings"] == {n: n for n in ports}, "occ_port_reassignment")
    proof = dict(volume_m3=mass, centroid_m=list(center), bbox_m=bounds, tolerance_m=tol,
                 surfaces={str(t): dict(area_m2=occ.getMass(2, t), source_face=f["source_face"],
                                        centroid_m=list(occ.getCenterOfMass(2, t))) for t, f in faces.items()})
    return physical, faces, proof


def on_surface(model, tag, face, tri, vectors, tol):
    centers = tri.mean(axis=1)
    lo, hi = np.array(face["bbox_m"])
    mask = np.all((tri >= lo-tol) & (tri <= hi+tol), axis=(1, 2))
    if face["planar"]:
        normal = np.array(face["outward_normal"])
        mask &= np.all(abs((tri-face["centroid_m"]) @ normal) <= tol, axis=1)
        mask &= vectors @ normal >= (1-1e-6)*norm(vectors, axis=1)
    else:
        radius = face["radius_m"]
        radial = tri-face["center_m"]
        if face["surface"] == "Cylinder":
            axis = np.array(face["axis"])
            radial -= (radial @ axis)[..., None]*axis
        mask &= np.all(abs(norm(radial, axis=2)-radius) <= tol, axis=1)
        # Bound chord sag at the barycentre by the mean squared radial edge length.
        delta = radial-np.roll(radial, 1, axis=1)
        sag = radius-norm(radial.mean(axis=1), axis=1)
        mask &= sag <= (delta**2).sum(axis=(1, 2))/(9*radius) + tol
    idx = np.flatnonzero(mask)
    if len(idx):
        _, uv = model.getClosestPoint(2, tag, centers[idx].ravel())
        normals = model.getNormal(tag, uv).reshape(-1, 3)
        mask[idx] &= (vectors[idx]*normals).sum(axis=1) > 0
        # Test the trim directly in UV. Reprojecting XYZ in isInside can
        # misclassify an interior point on a perforated planar face.
        if model.isInside(2, tag, uv, True) != len(idx):
            mask[idx] &= np.array([model.isInside(2, tag, pt, True) == 1 for pt in uv.reshape(-1, 2)])
    return mask


def exposed_edges(rings):
    edges = np.vstack([rings[:, [i, (i+1)%3]] for i in range(3)])
    keys, counts = np.unique(np.sort(edges, axis=1), axis=0, return_counts=True)
    return keys[counts == 1]


def check_adjacency(model, faces, seams, xyz, tol):
    """Every change of CAD face on the mesh must follow their common edge."""
    expected = defaultdict(set)
    for tag in faces:
        for _, edge in model.getBoundary([(2, tag)], combined=False, oriented=False):
            expected[edge].add(tag)
    curves = defaultdict(list)
    for edge, tags in expected.items():
        if len(tags) > 1:
            curves[tuple(sorted(tags))].append(edge)
    actual = defaultdict(list)
    for nodes, tags in seams.items():
        require(len(tags) == 2, "incomplete_mesh_seam")
        actual[tuple(sorted(tags))].append(nodes)
    require(actual.keys() == curves.keys(), "cad_adjacency_mismatch")
    for pair, segments in actual.items():
        pts = xyz[segments]
        found = np.zeros(len(pts), dtype=bool)
        for edge in curves[pair]:
            projected, _ = model.getClosestPoint(1, edge, pts.ravel())
            aligned = np.all(norm(projected.reshape(pts.shape)-pts, axis=2) <= tol, axis=1)
            require(aligned.any(), "missing_mesh_edge")
            found |= aligned
        require(found.all(), "off_contour_vertex")


def surface_checker(model, physical, faces, tol):
    seams = defaultdict(list)
    pending = set(physical)

    def check(name, xyz, rings, failures):
        group = physical[name]
        tri = xyz[rings]
        vectors = np.cross(tri[:, 2]-tri[:, 0], tri[:, 1]-tri[:, 0])/2
        areas = norm(vectors, axis=1)
        coverage = np.zeros(len(tri), dtype=int)
        expected = 0.
        weighted = np.zeros(3)
        curved = False
        for tag in group:
            face = faces[tag]
            selected = on_surface(model, tag, face, tri, vectors, tol)
            require(selected.any(), "missing_cad_surface:"+name)
            coverage += selected
            for edge in exposed_edges(rings[selected]):
                seams[tuple(edge)].append(tag)
            expected += face["area_m2"]
            weighted += np.asarray(face["centroid_m"])*face["area_m2"]
            curved |= any(e["curved"] for e in face["edges"])
        require(np.all(coverage == 1), "boundary_location:"+name)
        center = np.average(tri.mean(axis=1), axis=0, weights=areas)
        area = float(areas.sum())
        err = abs(area/expected-1)
        metrics = dict(area_m2=area, area_relative_error=err, centroid_m=center.tolist(), triangles=len(tri))
        if face["kind"] == "opening":
            normal = vectors.sum(axis=0)
            normal /= norm(normal)
            require(normal @ face["outward_normal"] >= 1-1e-6 and
                    norm(center-weighted/expected) <= max(1e-9, .005*math.sqrt(expected)), "port_pose:"+name)
            metrics["outward_normal"] = normal.tolist()
            if curved:
                metrics["rim_segments"] = len(exposed_edges(rings))
                require(metrics["rim_segments"] >= 32, "coarse_port_rim")
            if err > (.01 if curved else 1e-6):
                require(curved, "planar_opening_area")
                failures.append("port_area:"+name)
        elif err > .02:
            require(curved or any(not faces[t]["planar"] for t in group), "planar_wall_area")
            failures.append("wall_area:"+name)
        pending.remove(name)
        if not pending:
            check_adjacency(model, faces, seams, xyz, tol)
        return metrics
    return check

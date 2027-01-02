"""Compare face ownership and tetrahedra after spatial node correspondence."""
import math

import h5py
import numpy as np
from scipy.spatial import cKDTree

from ..geometry.domain_io import require
from ..post.connectivity import face_topology
from .domain_ascii import parse, topology
from .quality import measured_mesh_quality


def node_map(reference, actual, tolerance):
    require(reference.shape == actual.shape, "node_count_mismatch")
    distances, indices = cKDTree(reference).query(actual, k=2)
    require(np.all(distances[:, 0] <= tolerance) and np.all(distances[:, 1] > tolerance)
            and len(np.unique(indices[:, 0])) == len(actual), "ambiguous_node_mapping")
    return indices[:, 0]


def canonical_faces(rows, count):
    # Each cell is uniquely identified by its four sorted vertices. Map owner IDs
    # to that canonical order before comparing either side of a shared triangle.
    inner = rows[:, 4] >= 0
    owners = np.r_[rows[:, 3], rows[inner, 4]]
    vertices = np.vstack((rows[:, :3], rows[inner, :3]))[np.argsort(owners)]
    cells = np.sort(vertices.reshape(count, 12), axis=1)[:, ::3]
    rank = np.argsort(np.lexsort(cells.T))
    adj = np.full((len(rows), 2), -1)
    adj[:, 0] = rank[rows[:, 3]]
    adj[inner, 1] = rank[rows[inner, 4]]
    return np.column_stack((np.sort(rows[:, :3], axis=1), np.sort(adj, axis=1)))


def compare_faces(reference, actual, zones, count):
    left, right = (canonical_faces(rows, count) for rows in (reference, actual))
    for name, span in zones.items():
        a, b = left[span], right[span]
        require(np.array_equal(a[np.lexsort(a.T)], b[np.lexsort(b.T)]), "face_owner_mismatch:"+name)


def correspondence(source, case, selection, readback, quality):
    from .native_qualification import relative
    xyz, count, rows, zones, labels = parse(source, selection, readback["cell_count"])
    split = zones["interior"].stop
    tets, closure = topology(xyz, count, rows, split)
    volume = float(np.linalg.det(tets[:, 1:]-tets[:, :1]).sum()/6)
    diag = math.dist(xyz.min(0), xyz.max(0))
    tol = max(1e-9, 1e-7*diag)
    require(readback["zones"] == labels and count == quality["cell_count"] == readback["cell_count"]
            and len(xyz) == readback["node_count"] and len(rows) == readback["face_count"]
            and quality["components"] == 1 and quality["cell_types"] == [2]
            and relative(volume, quality["volume_m3"]) <= 1e-6, "mesh_inventory_mismatch")
    measured = measured_mesh_quality(case, max_cells=count)
    require(measured["metrics"] == quality["cff_diagnostics"] and all(measured[k] == quality[k] for k in
            ("zones", "volume_m3", "non_positive_cell_count", "components", "cell_types", "cell_count")),
            "cff_measurement_mismatch")
    with h5py.File(case, "r") as handle:
        mesh = handle["meshes/1"]
        points, faces, spans, owner, other = face_topology(mesh)
        require(mesh["cells/zoneTopology/name"].asstr()[0] == selection["fluid"]
                and spans.keys() == zones.keys() and len(rows) == len(faces)
                and all(len(face) == 3 for face in faces), "cff_topology_mismatch")
    mapping = node_map(xyz, points, tol)
    actual = np.column_stack((mapping[np.asarray(faces)], owner, other))
    ordered = np.empty_like(rows)
    for name, span in zones.items():
        target, interior = spans[name]
        require(bool(interior) == (name == "interior") and target.stop-target.start == span.stop-span.start,
                "zone_span_mismatch")
        ordered[span] = actual[target]
    _, cff_closure = topology(points[np.argsort(mapping)], count, ordered, split)
    compare_faces(rows, ordered, zones, count)
    require(quality["zones"].keys() == readback["boundaries"].keys(), "missing_boundary")
    for name, original in readback["boundaries"].items():
        zone = quality["zones"][name]
        require(relative(original["area_m2"], zone["area_m2"]) <= 1e-6
                and math.dist(original["centroid_m"], zone["centroid_m"]) <= tol, "boundary_geometry:"+name)
        if name in selection["ports"]:
            require(np.dot(original["outward_normal"], zone["mean_normal"]) >= 1-1e-6,
                    "port_normal:"+name)
    return dict(cell_count=count, node_count=len(xyz), face_count=len(rows), closure_max=max(closure, cff_closure),
                volume_m3=volume, components=1, lost_faces=0, duplicate_faces=0)

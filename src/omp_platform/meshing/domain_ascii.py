"""Strict inverse for the one-fluid, first-order tetrahedral Fluent ASCII subset."""
import re

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

from ..geometry.domain_io import require
from .gmsh_volume import FLUENT_FACE_CODES
from .tetra_quality import volume_ratio

_DECIMAL = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"
_NODE = re.compile(rf" *({_DECIMAL}) +({_DECIMAL}) +({_DECIMAL}) *")


def conditions(selection):
    return {"interior": "interior", selection["wall"]: "wall",
            **{name: "wall" for name in selection["obstacles"].values()},
            **{name: p["type"] for name, p in selection["ports"].items()}}


def parse(path, selection, limit):
    require(path.stat().st_size <= 128*1024**2, "mesh_file_limit")
    # splitlines() would silently treat ASCII controls such as VT and RS as newlines.
    lines = iter(path.read_bytes().decode("ascii").replace("\r\n", "\n").removesuffix("\n").split("\n"))

    def expect(line):
        require(next(lines, None) == line, "unexpected_ascii_section")

    def count(section, suffix):
        match = re.fullmatch(rf"\({section} \(0 1 ([0-9a-f]{{1,8}}) 0 {suffix}\)\)", next(lines, ""))
        require(match, "missing_mesh_count")
        return int(match[1], 16)

    expect("(2 3)")
    n, c, f = count(10, 3), count(12, 0), count(13, 0)
    require(0 < c <= limit and 4 <= n <= 4*c and 2*c < f <= 4*c, "mesh_count_or_budget")
    expect(f"(10 (1 1 {n:x} 1 3) (")
    xyz = np.empty((n, 3), dtype=float)
    for i in range(n):
        node = _NODE.fullmatch(next(lines, ""))
        require(node, "invalid_nodes")
        xyz[i] = tuple(map(float, node.groups()))
    require(xyz.shape == (n, 3) and np.isfinite(xyz).all() and len(np.unique(xyz, axis=0)) == n,
            "invalid_nodes")
    expect("))")
    expect(f"(12 (10 1 {c:x} 1 0) (")
    expect(" ".join(["2"]*c))
    expect("))")
    labels = {16: (selection["fluid"], "fluid")}
    zones = {}
    rows = np.empty((f, 5), dtype=np.int64)
    start = 0
    for zone, (name, kind) in enumerate(conditions(selection).items(), 17):
        code = FLUENT_FACE_CODES[kind]
        head = re.fullmatch(rf"\(13 \({zone:x} {start+1:x} ([0-9a-f]{{1,8}}) {code:x} 0\) \(",
                            next(lines, ""))
        require(head, "invalid_face_zone")
        end = int(head[1], 16)
        require(start < end <= f, "invalid_face_range")
        for i in range(start, end):
            line = next(lines, "")
            require(re.fullmatch(r"3(?: [0-9a-f]{1,8}){5}", line), "invalid_face_record")
            rows[i] = [int(x, 16) for x in line.split()[1:]]
        expect("))")
        labels[zone] = name, kind
        zones[name] = slice(start, end)
        start = end
    require(start == f, "incomplete_face_range")
    for zone, (name, kind) in labels.items():
        expect(f"(45 ({zone} {kind} {name})())")
    require(next(lines, None) is None, "trailing_mesh_data")
    return xyz, c, rows-1, zones, {name: dict(id=k, type=kind) for k, (name, kind) in labels.items()}


def topology(xyz, count, rows, split):
    rings, a, b = rows[:, :3], rows[:, 3], rows[:, 4]
    require(rings.min() >= 0 and rings.max() < len(xyz) and len(np.unique(rings)) == len(xyz)
            and a.min() >= 0 and a.max() < count and b[:split].min() >= 0 and b.max() < count
            and np.all(b[split:] == -1) and np.all(a != b), "invalid_mesh_reference")
    keys = np.sort(rings, axis=1)
    require(np.all(np.diff(keys, axis=1) > 0) and len(np.unique(keys, axis=0)) == len(keys),
            "degenerate_or_repeated_face")
    graph = coo_matrix((np.ones(split), (a[:split], b[:split])), shape=(count, count))
    require(connected_components(graph, directed=False, return_labels=False) == 1, "disconnected_cells")
    owners = np.r_[a, b[:split]]
    require(np.all(np.bincount(owners, minlength=count) == 4), "wrong_cell_face_count")
    # The writer winds the face into c0. Reverse it for the second owner.
    faces = np.vstack((rings, rings[:split, ::-1]))[np.argsort(owners, kind="stable")].reshape(count, 4, 3)
    ids = np.sort(faces.reshape(count, 12), axis=1).reshape(count, 4, 3)
    require(np.all(ids == ids[:, :, :1]) and np.all(np.diff(ids[:, :, 0], axis=1) > 0)
            and len(np.unique(ids[:, :, 0], axis=0)) == count, "invalid_or_duplicate_tetrahedron")
    opposite = ids[:, :, 0].sum(axis=1)[:, None] - faces.sum(axis=2)
    cells = np.column_stack((faces[:, 0], opposite[:, 0]))
    vectors = np.zeros((count, 3))
    total = np.zeros(count)
    for i in range(4):
        tri = xyz[faces[:, i]]
        cross = np.cross(tri[:, 1]-tri[:, 0], tri[:, 2]-tri[:, 0])
        det = np.einsum("ij,ij->i", cross, xyz[opposite[:, i]]-tri[:, 0])
        require(np.all(det > 0) and np.isfinite(det).all(), "nonpositive_or_reversed_cell")
        total += np.linalg.norm(cross, axis=1)
        vectors += cross
    closure = np.max(np.linalg.norm(vectors, axis=1)/total)
    require(closure <= 1e-7, "cell_closure")
    outer = rings[split:]
    edges = np.vstack([outer[:, [i, (i+1)%3]] for i in range(3)])
    require(np.array_equal(np.unique(edges, axis=0), np.unique(edges[:, ::-1], axis=0))
            and len(np.unique(edges, axis=0)) == len(edges), "nonmanifold_boundary")
    return xyz[cells], float(closure)


def contains(points, point):
    mask = np.all((points.min(axis=1) <= point) & (points.max(axis=1) >= point), axis=1)
    patch = points[mask]
    if not len(patch):
        return False
    basis = (patch[:, 1:]-patch[:, :1]).transpose(0, 2, 1)
    weights = np.linalg.solve(basis, (point-patch[:, 0])[:, :, None])[:, :, 0]
    return np.any((weights.min(axis=1) >= -1e-10) & (weights.sum(axis=1) <= 1+1e-10))


def read_mesh(path, binding, limit, check_surface):
    cad = binding["cad"]
    xyz, count, rows, zones, labels = parse(path, binding["selection"], limit)
    points, closure = topology(xyz, count, rows, zones["interior"].stop)
    require(contains(points, binding["selection"]["candidate_point_m"])
            and contains(points, cad["witness"]["point_m"])
            and not any(contains(points, pt) for pt in cad["obstacle_points_m"]), "wrong_fluid_space")
    score = volume_ratio(points)
    worst = int(score.argmin())
    p01, p05, p50 = np.percentile(score, [1, 5, 50], method="linear")
    volume = float(np.linalg.det(points[:, 1:]-points[:, :1]).sum()/6)
    error = abs(volume/cad["volume_m3"]-1)
    curved = any(not face["planar"] for face in cad["faces"])
    failures = []
    if error > (.01 if curved else 1e-6):
        require(curved, "planar_volume_mismatch")
        failures.append("curved_volume")
    if score[worst] < .03 or p05 < .25:
        failures.append("tetra_shape")
    boundaries = {name: check_surface(name, xyz, rows[s, :3], failures)
                  for name, s in zones.items() if name != "interior"}
    quality = dict(minimum=float(score[worst]), p01=p01, p05=p05, p50=p50, closure_max=closure,
                   worst_cell_id=worst+1, worst_center_m=points[worst].mean(axis=0).tolist(),
                   volume_m3=volume, volume_relative_error=error, failures=failures)
    return dict(cell_count=count, node_count=len(xyz), face_count=len(rows), components=1,
                zones=labels, boundaries=boundaries), quality

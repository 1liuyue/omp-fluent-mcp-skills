"""Independent readers for the two ASCII volume exports in the STEP regressions."""
from collections import Counter, defaultdict
from itertools import combinations
import math
import re

import numpy as np
from scipy.spatial import cKDTree
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components


def _key(nodes):
    return tuple(sorted(nodes))


def _gmsh(path):
    lines = iter(path.read_text(encoding='ascii').splitlines())

    def section(name):
        assert next(lines) == '$' + name
        rows = [next(lines).split() for _ in range(int(next(lines)))]
        assert next(lines) == '$End' + name
        return rows

    assert [next(lines) for _ in range(3)] == ['$MeshFormat', '2.2 0 8', '$EndMeshFormat']
    labels = {(int(d), int(tag)): name.strip('"') for d, tag, name in section('PhysicalNames')}
    nodes = section('Nodes')
    index = {int(row[0]): i for i, row in enumerate(nodes)}
    assert len(index) == len(nodes)
    xyz = np.array([row[1:] for row in nodes], float)
    cells, boundary = {}, {}
    for row in section('Elements'):
        _, kind, n, *data = map(int, row)
        ids = tuple(index[i] for i in data[n:])
        assert len(set(ids)) == len(ids) == {2: 3, 3: 4, 4: 4, 6: 6}[kind]
        if kind in (4, 6):
            assert labels[3, data[0]] == 'passage' and _key(ids) not in cells
            cells[_key(ids)] = ids
        else:
            assert _key(ids) not in boundary
            boundary[_key(ids)] = labels[2, data[0]]
    return xyz, cells, boundary


def _fluent(path, *, sealed=False):
    """Reconstruct oriented elements solely from Fluent face owners and cycles."""
    raw = path.read_text(encoding='ascii')
    labels = {int(z): (kind, name) for z, kind, name in
              re.findall(r'\(45 \((\d+) ([\w-]+) ([\w-]+)\)', raw)}
    expected = {('fluid', 'passage'), ('interior', 'interior'), ('wall', 'walls')}
    if not sealed:
        expected.update({('velocity-inlet', 'inflow'), ('pressure-outlet', 'outflow')})
    assert set(labels.values()) == expected
    faces, owners, boundary = {}, defaultdict(list), {}
    for section, header, body in re.findall(r'\((1[023]) \(([^)]+)\) \(\n(.*?)\n\)\)', raw, re.S):
        zone, start, end, code, _ = (int(x, 16) for x in header.split())
        if section == '10':
            xyz = np.fromstring(body, sep=' ').reshape(-1, 3)
            assert start == 1 and len(xyz) == end
        elif section == '12':
            types = list(map(int, body.split()))
            assert start == 1 and len(types) == end and labels[zone][0] == 'fluid'
        else:
            kind, name = labels[zone]
            assert code == {'interior': 2, 'wall': 3, 'velocity-inlet': 10, 'pressure-outlet': 5}[kind]
            assert start == len(faces) + 1
            for line in body.splitlines():
                n, *ids, left, right = (int(x, 16) for x in line.split())
                ring = tuple(i-1 for i in ids)
                key = _key(ring)
                assert len(set(ids)) == n == len(ids) and key not in faces
                assert min(ids) >= 1 and max(ids) <= len(xyz) and 0 < left <= len(types)
                assert (kind == 'interior') == bool(right) and 0 <= right <= len(types) and right != left
                faces[key] = (left, right)
                owners[left].append(ring)
                if right:
                    owners[right].append(ring[::-1])
                else:
                    boundary[key] = name
            assert end == len(faces)
    cells, ids_by_cell = {}, {}
    for i, kind in enumerate(types, 1):
        rings = owners[i]
        tri = [f for f in rings if len(f) == 3]
        base = tri[0]
        if kind == 2:
            assert len(rings) == len(tri) == 4
            tip, = set(tri[1]) - set(base)
            cell = (*base, tip)
        else:
            assert kind == 6 and len(rings) == 5 and len(tri) == 2
            # The intersection of the two quads at each base vertex gives its vertical edge.
            top = []
            for v in base:
                pair = [set(f) for f in rings if len(f) == 4 and v in f]
                assert len(pair) == 2
                opposite, = pair[0] & pair[1] & set(tri[1])
                top.append(opposite)
            cell = (*base, *top)
        assert _key(cell) not in cells
        cells[_key(cell)] = cell
        ids_by_cell[i] = _key(cell)
    # Fluent cycles point into c0. Check every cycle, including the quad
    # strips whose winding is otherwise lost when comparing unordered faces.
    for n in (3, 4):
        cycles = [ring for rings in owners.values() for ring in rings if len(ring) == n]
        p = xyz[cycles]
        centers = np.array([xyz[list(ids_by_cell[i])].mean(0) for i in range(1, len(types)+1)])
        owner = [i-1 for i, rings in owners.items() for ring in rings if len(ring) == n]
        normals = np.cross(p[:, 1]-p[:, 0], p[:, -1]-p[:, 0])
        assert ((normals*(centers[owner]-p.mean(1))).sum(1) > 0).all()
    adjacency = {key: {ids_by_cell[i] for i in pair if i} for key, pair in faces.items()}
    return xyz, cells, boundary, adjacency


def _topology(cells, boundary):
    faces = defaultdict(set)
    for key, cell in cells.items():
        if len(cell) == 4:
            sides = combinations(cell, 3)
        else:
            sides = [cell[:3], cell[3:]] + [(cell[i], cell[j], cell[j+3], cell[i+3])
                                            for i, j in combinations(range(3), 2)]
        for side in sides:
            faces[_key(side)].add(key)
    assert all(len(group) in (1, 2) for group in faces.values())
    assert {k for k, v in faces.items() if len(v) == 1} == boundary.keys()
    index = {k: i for i, k in enumerate(cells)}
    pairs = [tuple(index[c] for c in group) for group in faces.values() if len(group) == 2]
    graph = coo_matrix((np.ones(len(pairs)), tuple(zip(*pairs))), shape=(len(index),)*2)
    assert connected_components(graph, directed=False, return_labels=False) == 1
    return faces


def read_pair(path, *, sealed=False):
    xyz, cells, boundary = _gmsh(path.with_suffix('.msh2'))
    faces = _topology(cells, boundary)
    other, volumes, zones, adjacency = _fluent(path, sealed=sealed)
    assert adjacency == _topology(volumes, zones)
    distance, match = cKDTree(xyz).query(other)
    assert max(distance) < 1e-12 and len(other) == len(xyz) == len(set(match))

    def mapped(key):
        return _key(match[list(key)])

    assert cells.keys() == {mapped(key) for key in volumes}
    assert boundary == {mapped(key): label for key, label in zones.items()}
    assert faces == {mapped(key): {mapped(cell) for cell in group} for key, group in adjacency.items()}
    return [(xyz, cells, boundary), (other, volumes, zones)]


def _wedge_volume(p):
    # Linear on each section, quadratic between sections. Integrate exactly
    # and check the minima at all three corners, including interior extrema.
    rise = p[:, 3:] - p[:, :3]
    determinants = []
    for t in (0., .5, 1.):
        v = p[:, :3] + t*rise
        cross = np.cross(v[:, 1]-v[:, 0], v[:, 2]-v[:, 0])
        determinants.append((rise * cross[:, None]).sum(axis=2))
    low, mid, high = determinants
    a = 2*(low + high - 2*mid)
    b = high - low - a
    t = np.clip(-b / np.where(a > 0, 2*a, 1.), 0., 1.)
    assert min(low.min(), high.min(), (low + t*(b + t*a)).min()) > 0
    return (low + 4*mid + high).mean(axis=1)/12


def _outside_bore(points, radius):
    # Separate every projected cell hull from the open disk using a tangent
    # at a vertex or a line through two vertices. This catches bridging cells.
    separated = np.zeros(len(points), bool)
    for i, j in combinations(range(points.shape[1]), 2):
        delta = points[:, i] - points[:, j]
        normal = np.column_stack((-delta[:, 1], delta[:, 0]))
        length = np.linalg.norm(normal, axis=1)
        dots = (points * normal[:, None]).sum(axis=2)
        separated |= (length > 1e-10) & ((dots.min(1) >= radius*length) | (dots.max(1) <= -radius*length))
    for p in points.transpose(1, 0, 2):
        length = np.linalg.norm(p, axis=1)
        separated |= (length > 0) & ((points*p[:, None]).sum(axis=2).min(1) >= radius*length)
    assert separated.all()


def _walls(xyz, wedges, boundary, offset, bore):
    links = defaultdict(dict)
    for i, cell in enumerate(wedges):
        for a, b in [(cell[:3], cell[3:]), (cell[3:], cell[:3])]:
            links[_key(a)][i] = _key(b)
    used = set()
    faces = {key for key, name in boundary.items() if name == 'walls'}
    measured = {}
    for name, center, radius, sign in [('outer', [0, 0], 18., -1), ('inner', offset, bore, 1)]:
        if not radius:
            continue
        radial = np.linalg.norm(xyz[:, 1:]-center, axis=1)
        wall = [key for key in faces if np.max(abs(radial[list(key)]-radius)) < 1e-6]
        faces.difference_update(wall)
        p = xyz[wall]
        area = np.linalg.norm(np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0]), axis=1).sum()/2
        assert abs(area/(math.tau*radius*120)-1) <= .02, (name, area)
        if name == 'inner':
            chord = np.linalg.norm(np.diff(p[:, [0, 1, 2, 0], 1:], axis=1), axis=2).max()
            measured['bore_clear_mm'] = math.sqrt(radius**2-(chord/2)**2)
        result = dict(area_mm2=float(area), triangles=len(wall))
        for depth in (.1, .22, .364, .5368):
            next_layer = []
            for face in wall:
                i, = links[face].keys() - used
                used.add(i)
                next_layer.append(links[face][i])
            wall = next_layer
            errors = abs(sign*(radial[np.unique(wall)] - radius)/depth - 1.)
            median, p95 = np.percentile(errors, [50, 95])
            assert median <= .10 and p95 <= .20
            result[str(depth)] = [float(median), float(p95)]
        measured[name] = result
    assert not faces and len(used) == len(wedges)
    return measured


def _cap(xyz, boundary, cells, name, x, offset, bore, segments):
    faces = [f for f, label in boundary.items() if label == name]
    owners = {f: c for c in cells.values() if len(c) == 4 for f in combinations(sorted(c), 3) if f in boundary}
    edges = Counter()
    triangles = []
    for f in faces:
        if len(f) == 3:
            cycle = f
        else:
            # Order the quad around its center in the analytical port plane.
            yz = xyz[list(f), 1:]
            y, z = (yz - yz.mean(0)).T
            cycle = tuple(np.array(f)[np.argsort(np.arctan2(z, y))])
        edges.update(_key(e) for e in zip(cycle, cycle[1:] + cycle[:1]))
        triangles.append(cycle[:3])
        if len(cycle) == 4:
            triangles.append((cycle[0], *cycle[2:]))
    assert set(edges.values()) == {1, 2}
    nodes = {n for f in faces for n in f}
    assert len(nodes)-len(edges)+len(faces) == (0 if bore else 1)
    rim = {e for e, n in edges.items() if n == 1}
    for radius, center in [(18., [0, 0]), (bore, offset)]:
        if not radius:
            continue
        radial = np.linalg.norm(xyz[:, 1:]-center, axis=1)
        ring = [e for e in rim if max(abs(radial[list(e)] - radius)) < 1e-6]
        assert len(ring) >= 3 and (not segments or len(ring) == segments)
        degree = Counter(n for e in ring for n in e)
        assert set(degree.values()) == {2}
        angles = np.arctan2(*(xyz[list(degree), 1:]-center).T)
        ordered = np.array(list(degree))[np.argsort(angles)]
        assert set(ring) == {_key(e) for e in zip(ordered, np.roll(ordered, 1))}
        rim.difference_update(ring)
    assert not rim
    p = xyz[triangles]
    assert abs(p[:, :, 0]-x).max() < 1e-6
    cross = np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0])/2
    weights = np.linalg.norm(cross, axis=1)
    expected = math.pi*(18**2-bore**2)
    centroid = np.average(p.mean(1), weights=weights, axis=0)
    reference = np.r_[x, -np.asarray(offset)*bore**2/(18**2-bore**2)]
    assert abs(weights.sum()/expected-1) <= .02
    assert math.dist(centroid, reference) <= .02*math.sqrt(expected)
    sign = -1 if x == 0 else 1
    for f in faces:
        if len(f) == 3:
            assert (xyz[list(owners[f]), 0].mean()-x)*sign < 0
    normal = (cross*np.sign(cross[:, :1])*sign).sum(0)/weights.sum()
    assert math.dist(normal, [sign, 0, 0]) <= .02
    return dict(area_mm2=float(weights.sum()), centroid_mm=centroid.tolist(), normal=normal.tolist())


def measure(mesh, bore=7., offset=(0., 0.), inclined=False, segments=None):
    points, cells, boundary = mesh
    angle = math.radians(37 if inclined else 0)
    c, s = math.cos(angle), math.sin(angle)
    xyz = (points*1000 - ([30, -50, 17] if inclined else 0)) @ np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    tets = xyz[[v for v in cells.values() if len(v) == 4]]
    wedges = [v for v in cells.values() if len(v) == 6]
    volumes = np.linalg.det(tets[:, 1:]-tets[:, :1])/6
    total = volumes.sum() + _wedge_volume(xyz[wedges]).sum()
    assert volumes.min() > 0 and abs(total/(math.pi*(18**2-bore**2)*120)-1) <= .02
    report = dict(nodes=len(xyz), cells=len(cells), tets=len(tets), prisms=len(wedges), volume_mm3=float(total))
    report.update(_walls(xyz, wedges, boundary, offset, bore))
    if bore:
        for group in (tets, xyz[wedges]):
            _outside_bore(group[:, :, 1:]-offset, report['bore_clear_mm']-1e-7)
    for name, x in [('inflow', 0), ('outflow', 120)]:
        report[name] = _cap(xyz, boundary, cells, name, x, offset, bore, segments)
    distances = np.linalg.norm(tets.mean(1)-[60., -12.5, 0.], axis=1)
    for key, mask in [('ball', distances <= 5), ('far', distances >= 15)]:
        h = np.cbrt(6*math.sqrt(2)*volumes[mask])
        report[key] = dict(count=len(h), mm=np.percentile(h, [10, 50, 90]).tolist())
    return report


def compare(base, refined):
    b, r = base['ball'], refined['ball']
    f, g = base['far'], refined['far']
    assert b['count'] >= 10 and min(r['count'], f['count'], g['count']) >= 100
    assert r['mm'][1] <= min(1.275, .65*b['mm'][1], .60*g['mm'][1])
    assert abs(g['mm'][1]/f['mm'][1]-1) <= .15

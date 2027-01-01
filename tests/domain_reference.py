"""Second measurement of fixture files, using a scalar triple product and cofactor circumcenter."""
from collections import defaultdict

import numpy as np

from domain_damage import Mesh


def measure(path, reported):
    mesh = Mesh(path)
    owners = defaultdict(list)
    for rows in mesh.faces.values():
        for i, j, k, a, b in rows:
            owners[a].append((i, j, k))
            if b:
                owners[b].append((k, j, i))
    assert set(owners) == set(range(1, mesh.count+1))
    cells = []
    for index in range(1, mesh.count+1):
        faces = owners[index]
        assert len(faces) == 4
        nodes = set().union(*faces)
        assert len(nodes) == 4 and len({frozenset(f) for f in faces}) == 4
        cells.append([*faces[0], *nodes.difference(faces[0])])
    p = mesh.xyz[np.array(cells)-1]
    a, b, c = np.moveaxis(p[:, 1:]-p[:, :1], 1, 0)
    det = (a*np.cross(b, c)).sum(axis=1)
    assert np.all(det > 0)
    offset = sum((v*v).sum(axis=1)[:, None]*np.cross(w, u)
                 for v, w, u in ((a, b, c), (b, c, a), (c, a, b)))/(2*det[:, None])
    scores = 3*np.sqrt(3)*det/(16*np.linalg.norm(offset, axis=1)**3)
    actual = dict(zip(("minimum", "p01", "p05", "p50"), np.percentile(scores, [0, 1, 5, 50])))
    actual["volume_m3"] = det.sum()/6
    for key, value in actual.items():
        assert abs(value/reported[key]-1) < 1e-7, (key, value, reported[key])
    assert (actual["minimum"] >= .03 and actual["p05"] >= .25) == ("tetra_shape" not in reported["failures"])
    return dict(cells=mesh.count, **actual)

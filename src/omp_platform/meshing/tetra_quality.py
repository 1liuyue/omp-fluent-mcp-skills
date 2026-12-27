"""Local optimization of poorly shaped core tetrahedra without moving any prism vertex."""
import numpy as np
from scipy.optimize import minimize


def volume_ratio(points):
    """Signed tetrahedron volume divided by regular volume on the same circumsphere."""
    edge = points[:, 1:] - points[:, :1]
    det = np.linalg.det(edge)
    ok = det > 0
    ratio = np.zeros(len(points))
    if ok.any():
        sub = edge[ok]
        center = np.linalg.solve(sub, (sub**2).sum(axis=2, keepdims=True)/2)
        radius = np.linalg.norm(center[:, :, 0], axis=1)
        ratio[ok] = det[ok]*3*np.sqrt(3)/(16*radius**3)
    if not np.isfinite(ratio).all():
        raise ValueError('invalid_core_cell')
    return ratio


def improve_core(model, ports, physical, *, target=.16, max_moves=250):
    """Slide free cap nodes in-plane or interior nodes in 3D. Only accept local improvements."""
    mesh = model.mesh
    tags, coords, _ = mesh.getNodes()
    xyz = np.empty((int(max(tags))+1, 3))
    xyz[tags] = coords.reshape(-1, 3)
    _, connectivity = mesh.getElementsByType(4)
    cells = connectivity.reshape(-1, 4)
    locked = set(mesh.getElementsByType(6)[1])
    planes = {}
    for role, face, _ in ports.values():
        for surface in physical[role]:
            for node in mesh.getNodes(2, surface, includeBoundary=True, returnParametricCoord=False)[0]:
                if node not in locked:
                    planes[node] = np.asarray(face['outward_normal'])
    scores = volume_ratio(xyz[cells])
    before = float(scores.min())
    if before <= 0:
        raise ValueError('nonpositive_tetrahedron')
    # Connectivity is invariant during relaxation. Build the node stars once,
    # instead of scanning the entire volume for each candidate move.
    from scipy.sparse import csr_matrix
    incidence = csr_matrix((np.ones(cells.size, dtype=bool),
                            (cells.ravel(), np.repeat(np.arange(len(cells)), 4))),
                           shape=(len(xyz), len(cells)))
    moves = 0
    for _ in range(3):
        changed = False
        for index in np.argsort(scores):
            if scores[index] >= target or moves >= max_moves:
                continue
            for node in cells[index]:
                if node in locked:
                    continue
                i = int(node)
                ring = incidence.indices[incidence.indptr[i]:incidence.indptr[i+1]]
                patch = xyz[cells[ring]]
                replace = cells[ring]==node
                origin = xyz[node].copy()
                scale = np.min(np.linalg.norm(patch[~replace]-origin, axis=1))
                basis = np.eye(3)
                if node in planes:
                    basis = np.linalg.svd(planes[node][None,:])[2][1:]

                def cost(x):
                    patch[replace] = origin + (x @ basis)*scale
                    return -float(volume_ratio(patch).min())

                opt = minimize(cost, np.zeros(len(basis)), method='Powell',
                               bounds=[(-.32,.32)]*len(basis), options=dict(maxiter=6,xtol=1.e-4))
                if -cost(opt.x) > scores[ring].min()+1.e-6:
                    xyz[node] = patch[replace][0]
                    scores[ring] = volume_ratio(patch)
                    mesh.setNode(int(node), xyz[node], [])
                    moves += 1
                    changed = True
                if scores[index] >= target:
                    break
        if not changed or moves >= max_moves:
            break
    # Independently recheck the final mesh with the same strict routine as regional meshing.
    from .gmsh_regional import _equivolume_ratio
    if not np.allclose(scores, _equivolume_ratio(xyz[cells]), rtol=1e-8, atol=1e-12):
        raise ValueError('inconsistent_optimized_core')
    worst = cells[scores.argmin()]
    return dict(min_before=before, min_after=float(scores.min()), moves=moves,
                worst_center_m=xyz[worst].mean(axis=0).tolist(),
                worst_locked_nodes=sum(int(node in locked) for node in worst),
                move_limit_reached=moves >= max_moves)

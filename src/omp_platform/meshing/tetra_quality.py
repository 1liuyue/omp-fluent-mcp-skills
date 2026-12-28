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


def _constraints(mesh, cap_normals, physical):
    # Several non-parallel caps may have the same physical role. Constrain
    # each connected CAD cap separately. Lock every rim and shared node.
    locked = set(mesh.getElementsByType(6)[1]) | set(mesh.getElementsByType(7)[1])
    planes, incident = {}, {}
    for group in physical.values():
        for surface in group:
            nodes = set(mesh.getNodes(2, surface, includeBoundary=True, returnParametricCoord=False)[0])
            if surface not in cap_normals:
                locked.update(nodes)
                continue
            normal = np.asarray(cap_normals[surface], dtype=float)
            if (normal.shape != (3,) or not np.isfinite(normal).all()
                    or abs(np.linalg.norm(normal)-1) > 1.e-8):
                raise ValueError('invalid_cap_normal')
            interior = set(mesh.getNodes(2, surface, includeBoundary=False, returnParametricCoord=False)[0])
            locked.update(nodes - interior)
            triangles = mesh.getElementsByType(2, surface)[1].reshape(-1,3)
            if set(triangles.ravel()) != nodes:
                raise ValueError('incomplete_cap_triangulation')
            for node in interior:
                if node in planes:
                    locked.add(node)
                planes[node] = normal
                incident[node] = []
            for tri in triangles:
                for node in tri:
                    if node in interior:
                        incident[node].append(tri)
    return locked, planes, {k: np.asarray(v) for k,v in incident.items()}


def _signed_area(triangles, normal):
    edges = triangles[:,1:] - triangles[:,:1]
    return np.cross(edges[:,0], edges[:,1]) @ normal


def _safe_move(quality, current, target, dimensions):
    """Maximize the worst local quality while retaining every neighbour's required floor."""
    floor = np.minimum(current, target)
    worst = current.min()
    bounds = [(-.32,.32)]*dimensions

    def acceptable(x):
        if not np.isfinite(x).all() or (np.abs(x) > .32).any():
            return False
        trial = quality(x)
        return (np.isfinite(trial).all() and trial.min() > worst+1.e-6
                and np.all(trial >= floor-1.e-12))

    opt = minimize(lambda x: -quality(x).min(), np.zeros(dimensions), method='Powell',
                   bounds=bounds, options=dict(maxiter=6,xtol=1.e-4))
    if acceptable(opt.x):
        return opt.x

    # A maximin move can reduce a different, already marginal tetrahedron.
    # Include the floor during the search. A neighbour may stay exactly
    # on its original floor, especially with a tangential displacement.
    def margins(z):
        trial = quality(z[:-1])
        return np.concatenate((trial-floor, trial-z[-1]))

    result = minimize(lambda z: -z[-1], np.r_[np.zeros(dimensions),worst], method='SLSQP',
                      bounds=[*bounds,(worst,target)], constraints=dict(type='ineq',fun=margins),
                      options=dict(maxiter=24,ftol=1.e-11))
    delta = result.x[:-1]
    # Always verify actual geometry, including for a solver that reports
    # success at a slightly infeasible point. Try shorter steps on the same ray.
    if np.isfinite(delta).all():
        for fraction in (1., .999999, .95, .75, .5, .25):
            if acceptable(fraction*delta):
                return fraction*delta
    return None


def improve_core(model, cap_normals, physical, *, target=.16, max_moves=250):
    """Slide free cap nodes in-plane or interior nodes in 3D. Only accept local improvements."""
    mesh = model.mesh
    tags, coords, _ = mesh.getNodes()
    xyz = np.empty((int(max(tags))+1, 3))
    xyz[tags] = coords.reshape(-1, 3)
    _, connectivity = mesh.getElementsByType(4)
    cells = connectivity.reshape(-1, 4)
    locked, planes, incident = _constraints(mesh, cap_normals, physical)
    scores = volume_ratio(xyz[cells])
    before = float(scores.min())
    bad = int((scores < target).sum())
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
                    triangles = incident[node]
                    faces = xyz[triangles]
                    initial_area = _signed_area(faces, planes[node])

                def quality(x):
                    candidate = origin + (x @ basis)*scale
                    if node in planes:
                        faces[triangles==node] = candidate
                        if not np.all(_signed_area(faces, planes[node])*initial_area > 0):
                            return np.zeros(len(ring))
                    patch[replace] = candidate
                    return volume_ratio(patch)

                move = _safe_move(quality, scores[ring], target, len(basis))
                if move is not None:
                    scores[ring] = quality(move)
                    xyz[node] = patch[replace][0]
                    mesh.setNode(int(node), xyz[node], [])
                    moves += 1
                    changed = True
                if scores[index] >= target:
                    break
        if not changed or moves >= max_moves:
            break
    # Independently recheck the final mesh with the same strict routine as regional meshing.
    from .gmsh_regional import _equivolume_ratio
    final, observed, _ = mesh.getNodes()
    if (not np.array_equal(np.sort(tags), np.sort(final))
            or not np.array_equal(xyz[final], observed.reshape(-1,3))
            or not np.array_equal(cells, mesh.getElementsByType(4)[1].reshape(-1,4))):
        raise ValueError('optimized_mesh_readback_mismatch')
    if not np.allclose(scores, _equivolume_ratio(xyz[cells]), rtol=1e-8, atol=1e-12):
        raise ValueError('inconsistent_optimized_core')
    worst = cells[scores.argmin()]
    return dict(min_before=before, min_after=float(scores.min()), moves=moves, target=target,
                below_target_before=bad, below_target_after=int((scores < target).sum()),
                worst_center_m=xyz[worst].mean(axis=0).tolist(),
                worst_locked_nodes=sum(int(node in locked) for node in worst),
                move_limit_reached=moves >= max_moves)

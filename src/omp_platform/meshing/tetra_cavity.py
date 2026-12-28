"""Small closed tetrahedral cavities. No surface or prism coordinates may move."""
from collections import Counter
from itertools import combinations

import numpy as np
from scipy.optimize import minimize
from scipy.sparse import csr_matrix

from .gmsh_volume import _FACES
from .tetra_quality import volume_ratio


def _shell(cells):
    # Cancel oppositely wound pairs. Keep cyclic orientation on the shell.
    outer, paired = {}, set()
    for row in cells.tolist():
        for local in _FACES[4]:
            face = [row[i] for i in local]
            i = face.index(min(face))
            face = tuple(face[i:] + face[:i])
            key = tuple(sorted(face))
            if key in paired:
                raise ValueError("nonmanifold_cavity")
            if key in outer:
                if outer.pop(key) == face:
                    raise ValueError("misoriented_cavity")
                paired.add(key)
            else:
                outer[key] = face
    return outer


def _valid(xyz, old, new, target):
    if np.any(volume_ratio(xyz[new]) < target):
        return False
    # Positive orientation and the same oriented boundary imply the same
    # winding number inside (one) and outside (zero), ruling out overlaps.
    before = _shell(old)
    try:
        after = _shell(new)
    except ValueError:
        return False
    if before != after:
        return False
    def determinant_sum(cells):
        vertices = xyz[cells]
        return np.linalg.det(vertices[:, 1:] - vertices[:, :1]).sum()
    return np.isclose(determinant_sum(old), determinant_sum(new), rtol=1e-10, atol=0.)


def _swap(xyz, old, edge, target):
    if len(old) not in (3, 4):
        return None
    others = sorted(set(old.ravel()).difference(edge))
    if len(others) != len(old):
        return None
    triangulations = [[tuple(others)]] if len(others) == 3 else [
        [(*base, node) for node in others if node not in base]
        for base in combinations(others, 2) if not any(set(base) <= set(row) for row in old)]
    for triangles in triangulations:
        cells = np.asarray([(*face, pole) for face in triangles for pole in edge])
        pts = xyz[cells]
        reverse = np.linalg.det(pts[:, 1:] - pts[:, :1]) < 0
        cells[reverse] = cells[reverse][:, [0, 2, 1, 3]]
        if _valid(xyz, old, cells, target):
            return cells
    return None


def _fan(xyz, faces, point):
    return np.concatenate([xyz[faces], np.broadcast_to(point, (len(faces), 1, 3))], axis=1)


def _insert(xyz, cells, star, edge, neighbours, target):
    origin = xyz[list(edge)].mean(axis=0)
    scale = np.linalg.norm(xyz[edge[1]] - xyz[edge[0]])
    # Preserve the two-expansion candidate. A third shell can free
    # an insertion point that the original narrow star could not fit.
    for depth in range(4):
        shell = _shell(cells[sorted(star)])
        faces = np.asarray(list(shell.values()))
        scores = volume_ratio(_fan(xyz, faces, origin))
        if scores.min() >= target:
            return star, faces, origin
        grow = set()
        for face in faces[scores < target]:
            grow.update(neighbours(face) - star)
        can_grow = depth < 3 and bool(grow) and len(star | grow) <= 128
        if depth >= 2 or not can_grow:
            def cost(delta):
                return -volume_ratio(_fan(xyz, faces, origin + scale*delta)).min()
            opt = minimize(cost, np.zeros(3), method="Powell", bounds=[(-.3,.3)]*3,
                           options=dict(maxiter=6, xtol=1.e-4))
            if opt.success and -opt.fun >= target:
                return star, faces, origin + scale*opt.x
        if not can_grow:
            break
        star = star | grow
    return None


def repair(xyz, cells, target, limit):
    """Replace disjoint, complete internal edge stars in up to three passes."""
    xyz = np.asarray(xyz, dtype=float)
    cells = np.asarray(cells, dtype=np.int64)
    maximum = len(cells) + len(cells)//100
    swaps = additions = 0
    for _ in range(3):
        scores = volume_ratio(xyz[cells])
        if scores.min() <= 0:
            raise ValueError("nonpositive_tetrahedron")
        if scores.min() >= target or swaps + additions >= limit:
            break
        incidence = csr_matrix((np.ones(cells.size, dtype=bool),
                                (cells.ravel(), np.repeat(np.arange(len(cells)), 4))),
                               shape=(len(xyz), len(cells)))

        def neighbours(nodes):
            return set.intersection(*(set(incidence.indices[incidence.indptr[n]:incidence.indptr[n+1]])
                                      for n in nodes))

        removed, replacements, extra = set(), [], []
        count = len(cells)
        for i in np.argsort(scores, kind="stable"):
            if scores[i] >= target or swaps + additions >= limit:
                break
            if i in removed:
                continue
            candidates = []
            for edge in combinations(cells[i], 2):
                star = neighbours(edge)
                if star & removed or not 3 <= len(star) <= 128:
                    continue
                old = cells[sorted(star)]
                ring = Counter(n for n in old.ravel() if n not in edge)
                if set(ring.values()) != {2} or any(set(edge) <= set(f) for f in _shell(old)):
                    continue
                new = _swap(xyz, old, edge, target)
                if new is not None:
                    swaps += 1
                    break
                candidates.append((edge, star))
            else:
                for edge, star in candidates:
                    result = _insert(xyz, cells, star, edge, neighbours, target)
                    if result is None:
                        continue
                    star, faces, pos = result
                    if star & removed or count+len(faces)-len(star) > maximum:
                        continue
                    new = np.column_stack((faces, np.full(len(faces), len(xyz)+len(extra))))
                    if not _valid(np.vstack([xyz, *extra, pos]), cells[sorted(star)], new, target):
                        raise ValueError("invalid_tetrahedral_fan")
                    additions += 1
                    extra.append(pos)
                    break
                else:
                    continue
            removed.update(star)
            replacements.append(new)
            count += len(new) - len(star)
        if not removed:
            break
        cells = np.vstack([np.delete(cells, sorted(removed), axis=0), *replacements])
        if extra:
            xyz = np.vstack([xyz, *extra])
    return xyz, cells, dict(swaps=swaps, inserted=additions)


def search_target(quality):
    """Protect strict downstream thresholds against the ASCII coordinate round trip."""
    return quality["target"] + 1.e-9


def repair_mesh(mesh, core, quality, limit):
    """Rebuild only the pure tetrahedral region and verify Gmsh readback."""
    tags, points, _ = mesh.getNodes()
    xyz = np.zeros((int(max(tags))+1, 3))
    xyz[tags] = points.reshape(-1, 3)
    types = mesh.getElementTypes(3, core)
    _, nodes = mesh.getElementsByType(4, core)
    if set(types) != {4} or not np.array_equal(nodes, mesh.getElementsByType(4)[1]):
        raise ValueError("expected_single_tetrahedral_core")
    target = quality["target"]
    threshold = search_target(quality)
    updated, cells, report = repair(xyz, nodes.reshape(-1, 4), threshold, limit)
    if report["swaps"] or report["inserted"]:
        mesh.removeElements(3, core)
        if len(updated) > len(xyz):
            mesh.addNodes(3, core, np.arange(len(xyz), len(updated)), updated[len(xyz):].ravel())
        mesh.addElementsByType(core, 4, [], cells.ravel())
        ids, observed, _ = mesh.getNodes()
        if (not np.array_equal(np.sort(ids), np.sort(np.r_[tags, np.arange(len(xyz),len(updated),dtype=tags.dtype)]))
                or not np.array_equal(updated[ids], observed.reshape(-1, 3))
                or not np.array_equal(cells.ravel(), mesh.getElementsByType(4, core)[1])):
            raise ValueError("cavity_readback_mismatch")
    from .gmsh_regional import _equivolume_ratio
    scores = _equivolume_ratio(updated[cells])
    return dict(**report, search_target=threshold, cell_delta=len(cells)-len(nodes)//4, min_after=float(scores.min()),
                below_target_after=int((scores < target).sum()), target=target)

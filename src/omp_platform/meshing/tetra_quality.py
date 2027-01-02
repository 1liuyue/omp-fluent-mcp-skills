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


def _triangle_quality(faces):
    a, b, c = faces.transpose(1, 0, 2)
    area2 = np.linalg.norm(np.cross(b-a, c-a), axis=1)
    lengths2 = ((b-a)**2 + (c-b)**2 + (a-c)**2).sum(axis=1)
    return 2*np.sqrt(3)*area2/lengths2


def _cap_floors(mesh, caps, xyz, incident):
    # Include triangles with no free vertex in the combined order statistic.
    triangles = np.vstack([mesh.getElementsByType(2, cap)[1].reshape(-1, 3) for cap in caps])
    initial = _triangle_quality(xyz[triangles])
    if not np.isfinite(initial).all() or initial.min() <= 0:
        raise ValueError('invalid_cap_triangle')
    limit = .90*np.quantile(initial, .01, method='higher')
    return {node: np.minimum(_triangle_quality(xyz[star]), limit) for node, star in incident.items()}


def _protected_move(directions, evaluate, target, guard, stats, consider):
    best = None
    for delta, success in directions:
        if not success:
            stats['failed_directions'] += 1
            continue
        for fraction in (1., .95, .75, .5, .25, .125):
            step = fraction*delta
            trial = evaluate(step)
            if trial is None or not guard(trial):
                continue
            if consider is not None:
                consider(trial, fraction)
                continue
            gap = np.maximum(0., target-trial).sum()
            # Reaching the target takes precedence, with shorter steps
            # breaking ties between equally good reductions of the deficit.
            rank = (gap, step @ step)
            if best is None or rank < best[0]:
                best = rank, step, fraction
    if best is None:
        return None
    _, step, fraction = best
    stats['pending_fraction'] = fraction
    return step


def _safe_move(quality, current, target, dimensions, guard=None, stats=None, fine_check=None,
               consider=None):
    """Maximize the worst local quality while retaining every neighbour's required floor."""
    floor = np.minimum(current, target)
    worst = current.min()
    bounds = [(-.32,.32)]*dimensions

    def evaluate(x):
        if not np.isfinite(x).all() or (np.abs(x) > .32).any():
            return None
        trial = quality(x)
        if (np.isfinite(trial).all() and trial.min() > worst+1.e-6
                and np.all(trial >= floor-1.e-12)
                and (fine_check is None or fine_check(trial))):
            return trial
        return None

    opt = minimize(lambda x: -quality(x).min(), np.zeros(dimensions), method='Powell',
                   bounds=bounds, options=dict(maxiter=6,xtol=1.e-4))
    if guard is None:
        trial = evaluate(opt.x)
        if trial is not None and (consider is None or consider(trial, None)):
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
    if guard is not None:
        return _protected_move(((opt.x, opt.success), (delta, result.success)),
                               evaluate, target, guard, stats, consider)
    # Always verify actual geometry, including for a solver that reports
    # success at a slightly infeasible point. Try shorter steps on the same ray.
    if np.isfinite(delta).all():
        for fraction in (1., .999999, .95, .75, .5, .25):
            step = fraction*delta
            trial = evaluate(step)
            if trial is not None:
                if consider is None:
                    return step
                consider(trial, None)
    return None


def improve_core(model, cap_normals, physical, *, target=.16, max_moves=250):
    """Slide free cap nodes in-plane or interior nodes in 3D. Only accept local improvements."""
    return _improve_core(model, cap_normals, physical, target, max_moves, protect=False)


def improve_annular_core(model, cap_normals, physical, *, max_moves, refinements=()):
    """Protect the original cap shapes and core distribution on verified annular ports."""
    return _improve_core(model, cap_normals, physical, .16, max_moves, protect=True,
                         refinements=refinements)


def _in_refinements(points, refinements):
    centers = points.mean(axis=1)
    inside = np.zeros(len(centers), dtype=bool)
    for ball in refinements:
        inside |= np.linalg.norm(centers-ball['center_m'], axis=1) <= ball['radius_m']
    return inside


def _fine_gain(current, trial, inside, after, position, target, distance):
    gain = trial[position] - current[position]
    reached = trial[position] >= target
    if not reached and gain < 1.e-6:
        return None
    old = np.maximum(0., target-current)
    new = np.maximum(0., target-trial)
    return (reached, np.count_nonzero(old[inside])-np.count_nonzero(new[after]),
            old[inside].sum()-new[after].sum(), gain, old.sum()-new.sum(), -distance)


def _distribution_cost(values, reference):
    """Median rank imbalance, with a smooth tie-breaker across the central band."""
    a, median, b = reference
    imbalance = 2*np.count_nonzero(values < median) - len(values)
    if b-a <= np.spacing(b):
        return (imbalance,)
    return imbalance, np.clip((b-values)/(b-a), 0., 1.).sum() - len(values)/2


def _body_move(patch, replace, point, current, position, target, refinements, reference):
    """Shorten an accepted volume move only when its repair gains are retained."""
    origin = patch[replace][0]
    delta = point-origin
    scale = np.min(np.linalg.norm(patch[~replace]-origin, axis=1))
    inside = _in_refinements(patch, refinements)
    floor = np.minimum(current, target)

    def evaluate(candidate):
        patch[replace] = candidate
        trial = volume_ratio(patch)
        after = _in_refinements(patch, refinements)
        protected = (inside | after) & (current >= target)
        if (not np.isfinite(candidate).all() or np.any(np.abs(candidate-origin) > .32*scale + np.spacing(np.abs(origin)))
                or trial.min() <= current.min()+1.e-6 or np.any(trial < floor-1.e-12)
                or np.any((trial < target) & (protected | (inside != after)))):
            return None
        gap = np.maximum(0., target-trial)
        return trial, (np.count_nonzero(gap[after]), gap[after].sum(), gap.sum())

    original = evaluate(point)
    if original is None:
        raise ValueError('invalid_original_body_move')
    baseline, limits = original
    resolved = (current < target) & (baseline >= target)

    def preserves(result):
        if result is None:
            return False
        trial, losses = result
        return (trial[position] >= min(target, baseline[position])
                and np.all(trial[resolved] >= target)
                and all(new <= old for new, old in zip(losses, limits, strict=True)))

    # The subtracted old-star costs are identical for every candidate.
    best = (_distribution_cost(baseline, reference), 1.)
    for fraction in (.95, .75, .5, .25, .125):
        result = evaluate(origin + fraction*delta)
        if preserves(result):
            best = min(best, (_distribution_cost(result[0], reference), fraction))
    chosen = point if best[1] == 1. else origin + best[1]*delta
    checked = evaluate(chosen)
    if not preserves(checked):
        raise ValueError('inconsistent_body_move')
    return chosen, checked[0]


def _ideal_steps(vertex, opposite, basis, scale):
    """Point toward the optimal apex on the current side of the opposite face."""
    a, b, c = opposite
    u, v = b-a, c-a
    normal = np.cross(u, v)
    normal /= np.linalg.norm(normal)
    center = np.linalg.solve(np.stack((u, v, normal)), [u@u/2, v@v/2, 0.])
    height = np.copysign(np.sqrt(2)*np.linalg.norm(center), (vertex-a)@normal)
    direction = basis @ (a+center+height*normal-vertex) / scale
    direction /= max(1., np.max(np.abs(direction))/.32)
    for fraction in (1., .95, .75, .5, .25, .125):
        step = fraction*direction
        if np.max(np.abs(step)) <= .32:
            yield fraction, vertex + (step @ basis)*scale


def _ordinary_move(best, index, nodes, cells, xyz, scores, incidence, planes, incident,
                   floors, median_floor, target, refinements, reference, stats):
    """Compare the original move and bounded alternatives on one common set of cells."""
    if best is not None and best[4][np.searchsorted(best[2], index)] >= target:
        return best
    rings = {n: incidence.indices[incidence.indptr[n]:incidence.indptr[n+1]] for n in nodes}
    union = np.unique(np.concatenate(list(rings.values())))
    current = scores[union]
    pos = np.searchsorted(union, index)
    required = min(median_floor, np.median(scores))
    original = current.copy()
    region = _in_refinements(xyz[cells[union]], refinements)
    original_region = region.copy()
    if best is not None:
        previous = np.searchsorted(union, best[2])
        original[previous] = best[4]
        star = xyz[cells[best[2]]]
        star[cells[best[2]] == best[1]] = best[3]
        original_region[previous] = _in_refinements(star, refinements)
    resolved = (current < target) & (original >= target)

    def rank(values, distance):
        return (values[pos] >= target, np.count_nonzero(values >= target), values[pos],
                values.min(), -np.maximum(0., target-values).sum(),
                *(-v for v in _distribution_cost(values, reference)), -distance)

    first = best[1] if best is not None else None
    highest = rank(original, np.linalg.norm(best[3]-xyz[first])) if best is not None else None
    for node, ring in rings.items():
        if node == first:
            continue
        origin = xyz[node]
        patch = xyz[cells[ring]]
        mask = cells[ring] == node
        scale = np.linalg.norm(patch[~mask]-origin, axis=1).min()
        basis = np.eye(3)
        if node in planes:
            normal = planes[node]
            basis = np.linalg.svd(normal[None, :])[2][1:]
            faces = xyz[incident[node]]
            areas = _signed_area(faces, normal)
        inside = _in_refinements(patch, refinements)
        old = scores[ring]
        opposite = xyz[cells[index][cells[index] != node]]
        for fraction, point in _ideal_steps(origin, opposite, basis, scale):
            patch[mask] = point
            trial = volume_ratio(patch)
            if trial.min() <= old.min()+1.e-6 or np.any(trial < np.minimum(old, target)-1.e-12):
                continue
            after = _in_refinements(patch, refinements)
            protected = (inside | after) & (old >= target)
            if np.any((trial < target) & (protected | (inside != after))):
                stats['refinement_rejections'] += 1
                continue
            if node in planes:
                if np.maximum(0., target-trial).sum() > np.maximum(0., target-old).sum():
                    continue
                faces[incident[node] == node] = point
                if (np.any(areas*_signed_area(faces, normal) <= 0)
                        or np.any(_triangle_quality(faces) < floors[node]-1.e-12)):
                    stats['shape_rejections'] += 1
                    continue
                proposed = scores.copy()
                proposed[ring] = trial
                if np.median(proposed, overwrite_input=True) < required:
                    stats['median_rejections'] += 1
                    continue
            values = current.copy()
            positions = np.searchsorted(union, ring)
            values[positions] = trial
            proposed_region = region.copy()
            proposed_region[positions] = after
            if (values[pos] <= current[pos] or np.any(values[resolved] < target)
                    or np.count_nonzero(values[proposed_region] < target)
                    > np.count_nonzero(original[original_region] < target)
                    or np.maximum(0., target-values[proposed_region]).sum()
                    > np.maximum(0., target-original[original_region]).sum()
                    or np.maximum(0., target-values).sum() > np.maximum(0., target-current).sum()):
                continue
            value = rank(values, np.linalg.norm(point-origin))
            if highest is None or value > highest:
                highest = value
                best = value, node, ring, point, trial, fraction if node in planes else None
    return best


def _annular_candidates(cells, xyz, scores, target, refinements, locked, planes, served,
                        stalled, remaining, later_passes):
    bad = np.flatnonzero(scores < target)
    region = bad[_in_refinements(xyz[cells[bad]], refinements)]
    for cap in (False, True):
        for index in region[np.argsort(scores[region], kind='stable')]:
            nodes = [n for n in cells[index] if n not in locked and index not in stalled.get(n, ())
                     and (n in planes) == cap]
            if nodes:
                yield index, nodes, True

    # Reclassify after the fine moves. Only reserve for a free vertex whose
    # star has not already failed in its current configuration.
    bad = np.flatnonzero(scores < target)
    fine = _in_refinements(xyz[cells[bad]], refinements)
    pending = [i for i in bad[fine] if any(n not in locked and i not in stalled.get(n, ()) for n in cells[i])]
    for index, nodes in _ordinary_candidates(cells, scores, bad[~fine], locked, planes, served):
        # A neighbouring move can resolve a pending cell and release its slots.
        reserve = later_passes * np.count_nonzero(scores[pending] < target)
        if remaining - len(served) <= reserve:
            break
        yield index, nodes, False


def _ordinary_candidates(cells, scores, rest, locked, planes, served):
    # Count mixed cells once, trying their free volume nodes before cap nodes.
    bulk, caps = [], []
    for index in rest[np.argsort(scores[rest], kind='stable')]:
        free = [n for n in cells[index] if n not in locked]
        if free:
            free.sort(key=planes.__contains__)
            group = caps if free[0] in planes else bulk
            group.append((index, free))

    # Compare successful moves per initial candidate without rounding.
    i = j = bulk_moves = cap_moves = 0
    while i < len(bulk) or j < len(caps):
        if j == len(caps) or (i < len(bulk) and bulk_moves*len(caps) <= cap_moves*len(bulk)):
            index, nodes = bulk[i]
            i += 1
            yield index, nodes
            bulk_moves += index in served
        else:
            index, nodes = caps[j]
            j += 1
            yield index, nodes
            cap_moves += index in served


def _improve_core(model, cap_normals, physical, target, max_moves, *, protect, refinements=()):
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
    stats = None
    if protect:
        floors = _cap_floors(mesh, cap_normals, xyz, incident)
        median_floor = np.median(scores) - .001
        stats = dict(shape_rejections=0, median_rejections=0, refinement_rejections=0,
                     failed_directions=0, accepted_fractions={})
    # Connectivity is invariant during relaxation. Build the node stars once,
    # instead of scanning the entire volume for each candidate move.
    from scipy.sparse import csr_matrix
    incidence = csr_matrix((np.ones(cells.size, dtype=bool),
                            (cells.ravel(), np.repeat(np.arange(len(cells)), 4))),
                           shape=(len(xyz), len(cells)))
    moves = 0
    stalled = {}
    for iteration in range(3):
        changed = False
        served = set()
        if protect:
            reference = np.quantile(scores, [.49, .50, .51])
            candidates = _annular_candidates(cells, xyz, scores, target, refinements, locked, planes,
                                              served, stalled, max_moves-moves, 2-iteration)
        else:
            candidates = ((index, cells[index], False) for index in np.argsort(scores))
        for index, nodes, fine in candidates:
            if moves >= max_moves:
                break
            if scores[index] >= target or index in served:
                continue
            best = None
            for node in nodes:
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

                guard = None
                if protect and node in planes:
                    gap = np.maximum(0., target-scores[ring]).sum()
                    required = min(median_floor, np.median(scores))

                    def guard(trial):
                        # evaluate() has just updated faces for this exact trial.
                        if not np.all(_triangle_quality(faces) >= floors[node]-1.e-12):
                            stats['shape_rejections'] += 1
                            return False
                        if np.maximum(0., target-trial).sum() > gap:
                            return False
                        proposed = scores.copy()
                        proposed[ring] = trial
                        if np.median(proposed, overwrite_input=True) < required:
                            stats['median_rejections'] += 1
                            return False
                        return True

                fine_check = None
                if refinements:
                    inside = _in_refinements(patch, refinements)

                    def fine_check(trial):
                        # quality() has updated the star. Never hide a remaining
                        # deficit by moving its centroid across the union boundary.
                        after = _in_refinements(patch, refinements)
                        protected = (inside | after) & (scores[ring] >= target)
                        if np.any((trial < target) & (protected | (inside != after))):
                            stats['refinement_rejections'] += 1
                            return False
                        return True

                consider = None
                if fine:
                    position = np.flatnonzero(ring == index)[0]
                    feasible = False

                    def consider(trial, fraction):
                        nonlocal best, feasible
                        point = patch[replace][0]
                        rank = _fine_gain(scores[ring], trial, inside, _in_refinements(patch, refinements),
                                          position, target, np.linalg.norm(point-origin))
                        if rank is None:
                            return False
                        feasible = True
                        if best is None or rank > best[0]:
                            best = rank, node, ring.copy(), point.copy(), trial.copy(), fraction
                        return True

                move = _safe_move(quality, scores[ring], target, len(basis), guard, stats, fine_check, consider)
                if fine:
                    if not feasible:
                        stalled.setdefault(node, set()).add(index)
                    continue
                if move is not None:
                    trial = quality(move)
                    if protect:
                        best = None, node, ring, patch[replace][0].copy(), trial, stats.pop('pending_fraction', None)
                        break
                    scores[ring] = trial
                    xyz[node] = patch[replace][0]
                    mesh.setNode(int(node), xyz[node], [])
                    moves += 1
                    changed = True
                if scores[index] >= target:
                    break
            if protect and not fine:
                if best is not None and best[1] not in planes:
                    _, node, ring, point, _, _ = best
                    point, actual = _body_move(xyz[cells[ring]], cells[ring] == node, point,
                                               scores[ring], np.flatnonzero(ring == index)[0],
                                               target, refinements, reference)
                    best = None, node, ring, point, actual, None
                best = _ordinary_move(best, index, nodes, cells, xyz, scores, incidence, planes,
                                      incident, floors, median_floor, target, refinements, reference, stats)
            if best is not None:
                # Searches share mutable work arrays. Rebuild the selected star
                # from the live coordinates before committing its saved point.
                _, node, ring, point, expected, fraction = best
                patch = xyz[cells[ring]]
                patch[cells[ring] == node] = point
                actual = volume_ratio(patch)
                if not np.array_equal(actual, expected):
                    raise ValueError('inconsistent_refinement_move')
                if fine and node not in planes:
                    point, actual = _body_move(xyz[cells[ring]], cells[ring] == node, point,
                                               scores[ring], np.flatnonzero(ring == index)[0],
                                               target, refinements, reference)
                if fraction is not None:
                    counts = stats['accepted_fractions']
                    counts[str(fraction)] = counts.get(str(fraction), 0) + 1
                scores[ring] = actual
                xyz[node] = point
                mesh.setNode(int(node), point, [])
                moves += 1
                changed = True
                served.add(index)
            if stalled and index in served:
                for neighbour in cells[ring].ravel():
                    stalled.pop(neighbour, None)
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
                **({'cap_guard': stats} if protect else {}),
                below_target_before=bad, below_target_after=int((scores < target).sum()),
                worst_center_m=xyz[worst].mean(axis=0).tolist(),
                worst_locked_nodes=sum(int(node in locked) for node in worst),
                move_limit_reached=moves >= max_moves)

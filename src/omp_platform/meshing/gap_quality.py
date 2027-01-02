"""Read-only planar measurements from audited triangle connectivity."""

import math
from fractions import Fraction
from itertools import pairwise

import numpy as np

from .intent_compiler import MeshError


def _cross(a, b):
    return a[..., 0]*b[..., 1]-a[..., 1]*b[..., 0]


def _topology(cells):
    neighbors = [[] for _ in cells]
    edges = {}
    for i, cell in enumerate(cells):
        for a, b in pairwise((*cell, cell[0])):
            key = min(a, b), max(a, b)
            if key in edges:
                other = edges.pop(key)
                neighbors[other].append(i)
                neighbors[i].append(other)
            else:
                edges[key] = i
    seen, stack = {0}, [0]
    while stack:
        for j in neighbors[stack.pop()]:
            if j not in seen:
                seen.add(j)
                stack.append(j)
    if len(seen) != len(cells):
        raise MeshError("MESH_REGION_DRIFT")
    return neighbors


def _exact_segments(vertices, a, b):
    """Return normalized lengths from the stored binary64s, before projection."""
    ax, ay = map(Fraction, a)
    dx, dy = Fraction(b[0])-ax, Fraction(b[1])-ay
    spans = []
    for triangle in vertices:
        points = [(Fraction(x)-ax, Fraction(y)-ay) for x, y in triangle]
        side = [x*dy-y*dx for x, y in points]
        hits = []
        for j, value in enumerate(side):
            # A coincident edge is owned only by the triangle on the
            # positive side. Two hits at a single vertex give an empty span.
            if (value > 0) != (side[j-1] > 0):
                x, y = points[j-1]
                u, v = points[j]
                hits.append((x*v-y*u)/(side[j-1]-value))
        if hits:
            lo, hi = max(0, min(hits)), min(1, max(hits))
            if hi > lo:
                spans.append((lo, hi))
    if not spans:
        raise MeshError("MESH_GAP_COVERAGE_UNKNOWN")
    spans.sort()
    if any(end != start for (_, end), (start, _) in pairwise(spans)):
        raise MeshError("MESH_GAP_COVERAGE_UNKNOWN")
    return [hi-lo for lo, hi in spans], spans[0][0]+1-spans[-1][1]


def _exact_measure(vertices, a, b, width, count):
    lengths, mismatch = _exact_segments(vertices, a, b)
    if mismatch > Fraction(1, 10**7):
        raise MeshError("MESH_GAP_COVERAGE_UNKNOWN")
    # Bound the sum of squares using integer division to avoid building a
    # common denominator for long sections. Each remainder is < 1 grid unit.
    grid = 1 << 128
    lower = sum(grid*x.numerator**2 // x.denominator**2 for x in lengths)
    upper = lower+len(lengths)
    # Only use the enclosure if it proves both the decision and the
    # rounded value. A displayed K_eff can round to N from either side.
    if count*lower <= grid < count*upper or not lower or grid/upper != grid/lower:
        squared = sum(x*x for x in lengths)
        resolved = count*squared <= 1
        effective = float(1/squared)
    else:
        resolved = count*upper <= grid
        effective = grid/upper
    longest = max(lengths)
    return dict(K=len(lengths), K_eff=effective, max_segment=float(longest*Fraction(width)),
                coverage_error=float(mismatch), passed=len(lengths) >= count and resolved
                and 2*count*longest <= 3)


def measure_line(s, r, line, count):
    """Measure an axis-aligned section in transverse coordinates."""
    a, b = (line["s"], 0.), (line["s"], line["width"])
    return _measure_vertices(np.stack((s, r), axis=-1), a, b, line["width"], count)


def _measure_vertices(vertices, a, b, width, count):
    """Vectorized crossings with exact fallback for a near-degenerate section."""
    # Discard remote triangles before the exact fallback, using the actual
    # stored section rather than reconstructing its endpoints from a frame.
    inside = ((vertices.max(axis=1) >= np.minimum(a, b))
              & (vertices.min(axis=1) <= np.maximum(a, b))).all(axis=1)
    vertices = vertices[inside]
    if not len(vertices) or not math.isclose(math.dist(a, b), width, rel_tol=1e-7):
        raise MeshError("MESH_GAP_COVERAGE_UNKNOWN")
    axis = np.subtract(b, a)
    relative = vertices-a
    offset = _cross(relative, axis)
    scale = max(width, float(np.max(np.abs(relative))))
    eps = 64*math.ulp(scale)
    positive = offset > 0
    i, j = np.nonzero(positive != np.roll(positive, -1, axis=1))
    k = (j+1)%3
    denominator = offset[i, j]-offset[i, k]
    fraction = offset[i, j]/denominator
    positions = (relative @ axis)/float(axis @ axis)
    hits = (positions[i, j]+fraction*(positions[i, k]-positions[i, j])).reshape(-1, 2)
    low, high = hits.min(axis=1), hits.max(axis=1)
    # For a straddling edge the two offset errors enter the intersection
    # fraction as a convex combination divided by |cross(edge, axis)|.
    # Multiplying by edge length / width amplifies the existing normalized
    # roundoff band by at most 1/|sin(angle)|. Reclip if half the binary64
    # precision is at risk. This bound never grants a pass or snaps a point.
    edges = vertices[i, k]-vertices[i, j]
    amplification = np.hypot(edges[:, 0], edges[:, 1])*width/abs(denominator)
    error = eps/width*(1+float(amplification.max(initial=0.)))
    if (not error < math.sqrt(math.ulp(1.)) or np.any(abs(offset) <= eps*width)
            or np.any(high-low <= 2*error) or np.any(abs(high) <= error)
            or np.any(abs(low-1) <= error)):
        return _exact_measure(vertices, a, b, width, count)

    order = np.argsort(low)
    order = order[(high[order] > 0) & (low[order] < 1)]
    if not len(order):
        raise MeshError("MESH_GAP_COVERAGE_UNKNOWN")
    low, high = np.maximum(0., low[order]), np.minimum(1., high[order])
    lengths = high-low
    mismatch = float(low[0]+np.abs(low[1:]-high[:-1]).sum()+1-high[-1])
    if not np.isfinite(lengths).all():
        raise MeshError("MESH_GAP_COVERAGE_UNKNOWN")
    squared = float(np.square(lengths).sum())
    maximum = float(lengths.max())
    # Each normalized segment can move by 2*error. Propagate that to
    # sum(l^2), the maximum segment and the sum of coverage discrepancies.
    delta = 2*error
    square_error = delta*(2*float(lengths.sum())+len(lengths)*delta)
    if (mismatch+len(lengths)*delta >= 1e-7 or abs(squared-1/count) <= square_error
            or abs(maximum-1.5/count) <= delta):
        return _exact_measure(vertices, a, b, width, count)
    effective = 1/squared
    longest = maximum*width
    return dict(K=len(lengths), K_eff=effective, max_segment=longest,
                coverage_error=mismatch, passed=len(lengths) >= count and effective >= count
                and longest <= 1.5*width/count)


def _intersecting(xy, s, r, gap):
    """Separating axes of the control trapezoid and each triangle."""
    k = gap["slope"]
    candidates = np.flatnonzero((s.max(axis=1) >= 0) & (s.min(axis=1) <= gap["length"])
                                & ((r-k*s).max(axis=1) >= 0)
                                & ((r+k*s).min(axis=1) <= gap["width"]))
    tri = xy[candidates]
    edges = np.roll(tri, -1, axis=1)-tri
    corners = [end[key] for end in gap["ends"] for key in ("a", "b")]
    outside = np.logical_and.reduce([_cross(edges, p-tri) < 0 for p in corners])
    return candidates[~outside.any(axis=1)]


def _stats(indices, q, centers):
    if not len(indices):
        raise MeshError("MESH_GAP_QUALITY_UNKNOWN")
    values = q[indices]
    low = indices[values < .45]
    p01, p05, p50 = map(float, np.percentile(values, [1, 5, 50]))
    return dict(cells=len(indices), minimum=float(values.min()), p01=p01, p05=p05, p50=p50,
                low_count=len(low), low=[dict(cell=int(i), center=centers[i].tolist(),
                                              quality=float(q[i])) for i in low])


def diagnose(mesh, gaps, count):
    results = [None]*len(gaps)
    for zone, cells in mesh.cells.items():
        neighbors = _topology(cells)
        xy = np.array([[mesh.nodes[n] for n in cell] for cell in cells])
        edges = np.roll(xy, -1, axis=1)-xy
        q = 2*math.sqrt(3)*_cross(edges[:, 0], edges[:, 1])/(edges*edges).sum(axis=(1, 2))
        if not np.isfinite(q).all() or q.min() <= 0:
            raise MeshError("MESH_NON_POSITIVE_CELL")
        centers = xy.mean(axis=1)
        for index, gap in enumerate(gaps):
            if gap["zone"] != zone:
                continue
            coords = xy-gap["origin"]
            s, r = coords @ gap["tangent"], coords @ gap["normal"]
            core = _intersecting(xy, s, r, gap)
            layer = sorted({j for i in core for j in neighbors[i]}.difference(core))
            local = _stats(np.concatenate([core, np.asarray(layer, dtype=int)]), q, centers)
            # Sweep the sorted stations with a bounded active triangle set.
            low, high = s.min(axis=1), s.max(axis=1)
            starts, stops = np.argsort(low), np.argsort(high)
            active, begin, end = set(), 0, 0
            lines = []
            # Include the rounding displacement of the frozen endpoints
            # in the sweep margin. Keep a single margin for monotone events.
            drift = max(abs(float(np.dot(np.subtract(line[key], gap["origin"]), gap["tangent"]))-line["s"])
                        for line in gap["lines"] for key in ("a", "b"))
            tol = drift+64*math.ulp(max(gap["length"], float(np.max(np.abs(coords)))))
            for line in gap["lines"]:
                x = line["s"]
                while begin < len(starts) and low[starts[begin]] <= x+tol:
                    active.add(starts[begin])
                    begin += 1
                while end < len(stops) and high[stops[end]] < x-tol:
                    active.discard(stops[end])
                    end += 1
                ids = list(active)
                lines.append(_measure_vertices(xy[ids], line["a"], line["b"], line["width"], count))
            failed = [i for i, row in enumerate(lines) if not row["passed"]]
            shape = local["minimum"] >= .1 and local["p05"] >= .45
            results[index] = dict(lines=lines, failed=failed, local=local, core=_stats(core, q, centers),
                                  layer=_stats(np.array(layer), q, centers) if layer else None,
                                  shape_passed=shape, passed=not failed and shape)
    if None in results:
        raise MeshError("MESH_REGION_DRIFT")
    return results

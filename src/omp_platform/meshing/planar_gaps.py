"""Straight-sided planar channels. All distances and field coordinates are SI."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from itertools import combinations, islice, pairwise

import numpy as np

from .gap_precision import corners, executable_bounds, merge_bounds, qualify, target
from .intent_compiler import MeshError

MAX_CELLS = 200_000
MAX_LINES = 4096
MAX_GAPS = 128
MAX_EDGES = 512


def dot(p, q):
    return p[0]*q[0] + p[1]*q[1]


def delta(p, q):
    return p[0]-q[0], p[1]-q[1]


def shift(p, t, s):
    return p[0]+s*t[0], p[1]+s*t[1]


def unit(p):
    length = math.hypot(*p)
    return p[0]/length, p[1]/length


def left(t):
    return -t[1], t[0]


@dataclass(frozen=True)
class Side:
    ring: int
    depth: int
    zone: str
    indices: tuple
    labels: tuple
    a: tuple
    b: tuple
    length: float
    tangent: tuple
    inward: tuple


def _sides(loops, areas, parents, source):
    for i, ring in enumerate(loops):
        depth = len(parents[i])
        owner = i if depth % 2 == 0 else max(parents[i], key=lambda j: len(parents[j]))
        sign = 1 if (areas[i] > 0) == (depth % 2 == 0) else -1
        pts = ring.points
        # Start at a corner so a straight side can wrap across vertex zero.
        count = len(pts)-1
        turns = list(corners(source.points[i]))
        if len(turns) < 3:
            raise MeshError("MESH_GAP_UNKNOWN")
        for j, k in pairwise(turns + [turns[0]+count]):
            indices = tuple(n % count for n in range(j, k))
            a, b = pts[j], pts[k % count]
            t = unit(delta(b, a))
            normal = left(t)
            yield Side(i, depth, loops[owner].zone, indices, tuple(ring.edges[n] for n in indices),
                       tuple(a), tuple(b), math.dist(a, b), t, (sign*normal[0], sign*normal[1]))


def _width_error(first, second):
    """Absolute forward error in the local bisector frame, in metres.

    Allow two coordinate ULPs for rounding the input and the SI conversion.
    Only the two walls set this scale. A shadow endpoint limiting a section
    is inside their convex hull, so its projection has the same bound.
    """
    points = first.a, first.b, second.a, second.b
    span = max(math.dist(first.a, p) for p in points)
    coord = 2*math.hypot(*(max(math.ulp(p[i]) for p in points) for i in (0, 1)))
    # Difference of two points, including component subtraction rounding.
    diff = 2*coord + 2*math.ulp(span)
    eps = math.ulp(1.)
    # Normalizing a perturbed vector costs at most 2*|delta|/length,
    # plus rounding in hypot and division. The aligned sum is >= 2*cos(7.5 deg).
    d1, d2 = (2*diff/side.length + 4*eps for side in (first, second))
    axis = 1.02*(d1+d2) + 8*eps
    projection = diff + span*axis + 4*math.ulp(span)
    # slope = dot(t1,n)/dot(t1,t), denominator >= cos(7.5 deg).
    # width = y + slope*(x-2*s), |slope| < .132, |x-2*s| <= 3*span.
    slope = 2*(d1+axis+4*eps)
    return 1.5*projection + 3*span*slope + 8*math.ulp(span)


def _visible(first, second, sides, tolerance, deviation, turn):
    """Subtract closed shadows, including isolated transverse blockers.

    Between two projection events a third edge cannot enter or leave the
    open strip through a wall, since rings have already passed intersection
    checks. One interior point therefore classifies its entire projection.
    """
    cosine = dot(first.tangent, second.tangent)
    # Only cull clearly ineligible pairs. Neither this band nor the length
    # band below grants eligibility. Both decisions use source numbers.
    angle_error = tolerance/min(first.length, second.length) + float(turn)
    if abs(cosine) < math.cos(math.radians(15))-angle_error or dot(first.inward, second.inward) >= 0:
        return
    t = unit(shift(first.tangent, second.tangent, 1 if cosine > 0 else -1))
    n = left(t)
    if dot(first.inward, n) < 0:
        n = -n[0], -n[1]

    def project(p):
        v = delta(p, first.a)
        return dot(v, t), dot(v, n)

    x, y = project(second.a)
    lo, hi = sorted((x, project(second.b)[0]))
    lo, hi = max(0., lo), min(project(first.b)[0], hi)
    if hi <= lo:
        return
    slope = dot(first.tangent, n)/dot(first.tangent, t)
    # In the bisector frame both slopes have the same magnitude.
    intercept = y + slope*x
    if intercept - slope*(lo+hi) <= 0:
        return
    shadows = []
    for edge in sides:
        if edge is first or edge is second:
            continue
        (u, v), (w, z) = sorted((project(edge.a), project(edge.b)))
        a, b = max(lo, u), min(hi, w)
        if b < a or b <= lo+tolerance or a >= hi-tolerance:
            continue
        s = (a+b)/2
        height = (v+z)/2 if w == u else v + (z-v)*((s-u)/(w-u))
        if slope*s < height < intercept-slope*s:
            shadows.append((a, b))
    error = _width_error(first, second)
    start = lo
    for end, after in sorted(shadows) + [(hi, hi)]:
        length = end-start
        if length > tolerance:
            widths = [intercept-2*slope*s for s in (start, end)]
            if length+4*error >= 2*(max(widths)-float(deviation)):
                if min(widths) <= tolerance:
                    raise MeshError("MESH_GAP_UNKNOWN")
                a = shift(shift(first.a, t, start), n, slope*start)
                yield dict(zone=first.zone, projection=(start, end), sides=[asdict(first), asdict(second)],
                           origin=a, tangent=t, normal=n, slope=slope, width=widths[0],
                           width_error_m=error,
                           length=length, g_min=min(widths), g_max=max(widths),
                           narrow_s=0. if widths[0] <= widths[1] else length,
                           area=length*sum(widths)/2, occluded=bool(shadows),
                           truncated=start > lo or end < hi, degenerate=False)
        start = max(start, after)


def section(gap, s):
    p = shift(gap["origin"], gap["tangent"], s)
    a = shift(p, gap["normal"], gap["slope"]*s)
    width = gap["width"] - 2*gap["slope"]*s
    return dict(s=s, a=a, b=shift(a, gap["normal"], width), width=width)


def _freeze(gap, count, maximum, minimum, remaining, source, qualified):
    length = gap["length"]
    ratio = length/gap["g_min"]
    if ratio > MAX_LINES:
        raise MeshError("MESH_GAP_LINE_BUDGET")
    intervals = max(10, math.ceil(1.8*ratio))
    inset = min(.01*length, .25*gap["g_min"])
    padding = max(1, math.ceil(2*(.05*length-inset)/gap["g_min"]))
    if intervals+1+2*padding > remaining:
        raise MeshError("MESH_GAP_LINE_BUDGET")
    goal = target(source, gap, count, minimum, maximum, qualified)
    if not minimum <= goal <= maximum:
        raise MeshError("MESH_GAP_UNKNOWN")
    stations = [length*(.05 + .9*i/intervals) for i in range(intervals+1)]
    margin = [inset+(.05*length-inset)*i/padding for i in range(padding)]
    stations = margin + stations + [length-s for s in reversed(margin)]
    if not math.isfinite(gap["g_min"]/maximum):
        raise MeshError("MESH_GAP_CELL_BUDGET")
    comparison = gap["size_comparison"]
    gap.update(target=goal, snapped=any(comparison[key]["relation"] == "equal" for key in ("minimum", "maximum")),
               background_cells=gap["g_min"]/maximum,
               lines=[section(gap, s) for s in stations],
               ends=[section(gap, s) for s in (0, length)])


def field(gap, index, start, end, size, background):
    return dict(channel=index, start=start, end=end, size=size,
                transition=3*(background-size), origin=gap["origin"], tangent=gap["tangent"],
                normal=gap["normal"], slope=gap["slope"], width=gap["width"])


def field_size(x, y, background, fields):
    """Min of oriented strips. Linear growth 1:3 in the bisector frame."""
    minimum = np.minimum if isinstance(x, np.ndarray) else min
    maximum = np.maximum if isinstance(x, np.ndarray) else max
    h = background
    for f in fields:
        a, b = x-f["origin"][0], y-f["origin"][1]
        s = dot((a, b), f["tangent"])
        r = dot((a, b), f["normal"])
        distance = maximum(maximum(f["start"]-s, s-f["end"]),
                           maximum(f["slope"]*s-r, r+f["slope"]*s-f["width"]))
        h = minimum(h, f["size"]+maximum(distance, 0.)/3)
    return h


def _samples(loops, fields, resolution):
    """Midpoint quadrature on even-odd vertical spans, split at vertices.

    The weights integrate constant density exactly even for thin islands.
    Include field corners to sample localized refinements on large domains.
    """
    edges = [(a, b) if a[0] < b[0] else (b, a)
             for loop in loops for a, b in pairwise(loop.points) if a[0] != b[0]]
    xs, ys = [set(p[i] for loop in loops for p in loop.points) for i in range(2)]
    for f in fields:
        for s in (f["start"], f["end"]):
            for key in ("a", "b"):
                x, y = section(f, s)[key]
                xs.add(x)
                ys.add(y)
    for axis in (xs, ys):
        axis.update(np.linspace(min(axis), max(axis), resolution+1).tolist())
    levels = np.array(sorted(ys))
    for l, r in pairwise(sorted(xs)):
        x = l+(r-l)/2
        heights = sorted(a[1]+(b[1]-a[1])*((x-a[0])/(b[0]-a[0]))
                         for a, b in edges if a[0] <= x < b[0])
        if len(heights) % 2:
            raise MeshError("MESH_GAP_UNKNOWN")
        for low, high in zip(heights[::2], heights[1::2]):
            cuts = np.concatenate(([low], levels[(levels > low) & (levels < high)], [high]))
            yield x, cuts[:-1]+np.diff(cuts)/2, np.diff(cuts)*(r-l)


def estimate_cells(loops, fields, background, resolution):
    # Batch the spans for vectorized field evaluation with bounded scratch space.
    pieces = _samples(loops, fields, resolution)
    area = cost = 0.
    while batch := list(islice(pieces, 1024)):
        x = np.concatenate([np.full_like(y, x) for x, y, _ in batch])
        y = np.concatenate([y for _, y, _ in batch])
        weights = np.concatenate([w for _, _, w in batch])
        h = field_size(x, y, background, fields)
        area += float(weights.sum())
        cost += float((weights/h/h).sum())
    return area, cost*4/math.sqrt(3)


def budget(loops, fields, background, estimate, limit):
    # Boundary subdivisions alone can exhaust Gmsh on long thin appendages.
    # On each edge, bound the strip contribution by its projected support.
    boundary = 0
    for loop in loops:
        for a, b in pairwise(loop.points):
            length = math.dist(a, b)
            divisions = length/background
            for f in fields:
                u, v = 0., 1.
                x, y = delta(a, f["origin"]), delta(b, a)
                s, ds = dot(x, f["tangent"]), dot(y, f["tangent"])
                r, dr = dot(x, f["normal"]), dot(y, f["normal"])
                k = f["slope"]
                for value, rate in ((s-f["end"], ds), (f["start"]-s, -ds),
                                    (k*s-r, k*ds-dr), (r+k*s-f["width"], dr+k*ds)):
                    if rate > 0:
                        v = min(v, (f["transition"]-value)/rate)
                    elif rate < 0:
                        u = max(u, (f["transition"]-value)/rate)
                    elif value > f["transition"]:
                        v = -1.
                if v > u:
                    divisions += length*(v-u)*(1/f["size"]-1/background)
            if not math.isfinite(divisions) or divisions > limit:
                raise MeshError("MESH_GAP_CELL_BUDGET")
            boundary += math.ceil(divisions)
    if not math.isfinite(estimate) or max(estimate, boundary-2*len(loops)) > limit:
        raise MeshError("MESH_GAP_CELL_BUDGET")
    return boundary


def plan_gaps(loops, areas, parents, minimum, maximum, count, report, source):
    sides = list(_sides(loops, areas, parents, source))
    errors = [64*math.ulp(max(abs(c) for point in (s.a, s.b) for c in point)) for s in sides]
    if any(edge.length <= error for edge, error in zip(sides, errors)):
        raise MeshError("MESH_GAP_UNKNOWN")
    gaps = []
    report.update(channels=gaps, scope="visible opposing straight sides <=15 deg, L >= 2*g_max",
                  outside_scope="UNKNOWN", field_rule="Min, linear growth 1:3 in channel coordinates")
    remaining = MAX_LINES
    minimum, maximum = executable_bounds(source, minimum, maximum)
    report["executable_bounds"] = dict(minimum=minimum, maximum=maximum)
    bounds = [merge_bounds(source.points[s.ring], s.indices) for s in sides]
    for (first, e1, (d1, t1)), (second, e2, (d2, t2)) in combinations(zip(sides, errors, bounds), 2):
        if (first.zone != second.zone or first.a in (second.a, second.b)
                or first.b in (second.a, second.b)):
            continue
        # Only broaden the candidate search by measured chord deviations.
        # qualify must prove eligibility for the full uncertainty interval.
        deviation = d1+d2
        for gap in _visible(first, second, sides, max(e1, e2), deviation, t1+t2):
            qualified = qualify(source, gap, deviation)
            if qualified is None:
                continue
            if len(gaps) >= MAX_GAPS:
                raise MeshError("MESH_GAP_CHANNEL_BUDGET")
            gaps.append(gap)
            _freeze(gap, count, maximum, minimum, remaining, source, qualified)
            remaining -= len(gap["lines"])
    if not gaps:
        raise MeshError("NO_APPLICABLE_GAP")
    finest = min(g["target"] for g in gaps)
    fields = [field(g, i, 0., g["length"], g["target"], maximum)
              for i, g in enumerate(gaps) if g["target"] < maximum]
    area = math.fsum(abs(a)*(-1 if len(p)%2 else 1) for a, p in zip(areas, parents))
    if (not 0 < area < math.inf or area/maximum/maximum*4/math.sqrt(3) > MAX_CELLS
            or any(g["area"]/g["target"]/g["target"]*4/math.sqrt(3) > MAX_CELLS for g in gaps)):
        raise MeshError("MESH_GAP_CELL_BUDGET")
    coarse = estimate_cells(loops, fields, maximum, 48)[1]
    computed, local = estimate_cells(loops, fields, maximum, 96)
    if not math.isclose(computed, area, rel_tol=1e-7) or not math.isfinite(local):
        raise MeshError("MESH_GAP_UNKNOWN")
    uniform = computed/finest/finest*4/math.sqrt(3)
    if not math.isfinite(uniform) or uniform <= 0 or not math.isfinite(coarse):
        raise MeshError("MESH_GAP_UNKNOWN")
    saving = 1-local/uniform
    if all(g["size_comparison"]["maximum"]["relation"] != "below" for g in gaps):
        strategy, reason = "background", "all channels resolved by background"
    elif saving >= .2:
        strategy, reason = "local", "background insufficient, estimated saving >= 20%"
    else:
        strategy, reason = "uniform", "background insufficient, estimated saving < 20%"
    report.update(strategy=strategy, reason=reason, estimates=dict(
        uniform=uniform, local=local, local_quadrature_delta=abs(local-coarse),
        background=computed/maximum/maximum*4/math.sqrt(3), saving=saving, area=area))
    return (finest, [], uniform) if strategy == "uniform" else (maximum, fields, local)


def repair_fields(report, background):
    """Cover contiguous failure runs out to the neighboring half stations."""
    additions = []
    count = report["cells_per_gap"]
    minimum = report["executable_bounds"]["minimum"]
    for index, (gap, result) in enumerate(zip(report["channels"], report["attempts"][0]["channels"])):
        if result["passed"]:
            continue
        stations = [line["s"] for line in gap["lines"]]
        failed = set(result["failed"])
        if not result["shape_passed"]:
            for cell in result["local"]["low"]:
                s = dot(delta(cell["center"], gap["origin"]), gap["tangent"])
                failed.add(min(range(len(stations)), key=lambda j: abs(stations[j]-s)))
        start = None
        for j in range(len(stations)+1):
            if j in failed:
                if start is None:
                    start = j
                continue
            if start is None:
                continue
            worst = min(row["K_eff"] for row in result["lines"][start:j])
            old = min(gap["target"], background)
            new = max(minimum, old*min(.8, .9*worst/count))
            if new >= old:
                raise MeshError("MESH_GAP_REPAIR_SIZE_LIMIT")
            a = (stations[start-1]+stations[start])/2 if start else 0.
            b = (stations[j-1]+stations[j])/2 if j < len(stations) else gap["length"]
            additions.append(dict(field(gap, index, a, b, new, background),
                                  first_line=start, last_line=j-1, previous=old, min_effective=worst))
            start = None
    if not additions:
        raise MeshError("MESH_GAP_UNKNOWN")
    return additions

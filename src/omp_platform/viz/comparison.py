"""Area overlay of two piecewise-constant planar solutions, in physical units."""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from .distributions import clipped_areas, distribution
from .planes import plane_basis, project
from .regions import polygons_for


@dataclass
class Domain:
    data: object
    zone: str
    role: tuple
    start: int
    polygons: np.ndarray
    surface: object
    values: np.ndarray
    ids: np.ndarray


@dataclass
class Overlay:
    sides: tuple
    left: np.ndarray
    right: np.ndarray
    area: np.ndarray
    pieces: np.ndarray
    delta: np.ndarray
    stats: dict
    candidate_pairs: int


def selected(data, role, *, native_only=False):
    import shapely as sh

    if data.association != "cell" or data.x_unit != "m":
        raise ValueError("VIZ_REGION_IDENTITY_REQUIRED")
    roles = data.region_roles
    if not roles and native_only:
        roles = tuple((name, "unknown", "", "") for name, _ in data.regions)
    if len(data.regions) != len(roles):
        raise ValueError("VIZ_REGION_IDENTITY_REQUIRED")
    matches = [i for i, row in enumerate(roles) if row[0] == role]
    if len(matches) != 1:
        raise ValueError("VIZ_REGION_IDENTITY_REQUIRED")
    (i,) = matches
    identity = roles[i]
    if not native_only and (not all(identity) or identity[1] not in ("solid", "fluid")):
        raise ValueError("VIZ_REGION_IDENTITY_REQUIRED")
    name, count = data.regions[i]
    start = sum(n for _, n in data.regions[:i])
    cut = slice(start, start + count)
    xy, _ = project(data.points_m, normal=data.normal)
    polys = polygons_for(xy, data.faces[cut])
    areas = sh.area(polys)
    if not np.all(sh.is_valid(polys)) or not np.isfinite(areas).all() or np.any(areas <= 0):
        raise ValueError("VIZ_INVALID_AREAS")
    # A coverage can have T-junctions. Fall back to a general union for those.
    try:
        surface = sh.coverage_union_all(polys)
        if not surface.is_valid:
            surface = sh.union_all(polys)
    except sh.errors.GEOSException:
        surface = sh.union_all(polys)
    if not surface.is_valid or not math.isclose(surface.area, math.fsum(areas), rel_tol=1e-10):
        raise ValueError("VIZ_REGION_OVERLAP")
    tree = sh.STRtree(polys)
    for begin in range(0, len(polys), 2048):
        j, k = tree.query(polys[begin : begin + 2048])
        j += begin
        j, k = _interior(polys, polys, j[j < k], k[j < k])
        if len(j) and np.any(sh.area(sh.intersection(polys[j], polys[k])) > 0):
            raise ValueError("VIZ_REGION_OVERLAP")
    values = np.asarray(data.values[cut], float)
    if data.unit == "K":
        values = values - 273.15
    elif data.unit not in ("degC", "°C"):
        raise ValueError("VIZ_TEMPERATURE_UNIT")
    ids = np.asarray(data.source_indices[cut] if data.source_indices else range(start, start + count))
    return Domain(data, name, identity, start, polys, surface, values, ids)


def _interior(a, b, i, j):
    import shapely as sh

    x, y = sh.bounds(a[i]), sh.bounds(b[j])
    keep = np.all(np.minimum(x[:, 2:], y[:, 2:]) > np.maximum(x[:, :2], y[:, :2]), axis=1)
    return i[keep], j[keep]


def _intersections(a, b, reverse):
    import shapely as sh

    tree = sh.STRtree(b)
    for start in range(0, len(a), 2048):
        i, j = tree.query(a[start : start + 2048])
        i, j = _interior(a, b, i + start, j)
        if not len(i):
            continue
        pieces = sh.intersection(b[j], a[i]) if reverse else sh.intersection(a[i], b[j])
        keep = sh.area(pieces) > 0
        yield i[keep], j[keep], pieces[keep], len(i)


def native_stats(side, owned=None):
    import shapely as sh

    native = sh.area(side.polygons)
    full, _, _ = distribution(side.values, native)
    peaks = np.flatnonzero(side.values == full["maximum"])
    full.update(
        zone=side.zone,
        peak_count=len(peaks),
        peaks=[
            dict(
                index=int(k + side.start),
                source=int(side.ids[k]),
                xy_m=list(side.polygons[k].centroid.coords[0]),
                fraction=float(owned[k] / native[k]) if owned is not None else None,
            )
            for k in peaks
        ],
    )
    return full


def _marginal(side, index, weights, common):
    import shapely as sh

    native = sh.area(side.polygons)
    owned = np.bincount(index, weights=weights, minlength=len(native))
    clipped = clipped_areas(side.polygons, common)
    if np.any(owned > native * (1 + 1e-8)) or np.any(
        abs(owned - clipped) > 1e-8 * np.maximum(owned, clipped)
    ):
        raise ValueError("VIZ_COVERAGE_DRIFT")
    full = native_stats(side, owned)
    shared, _, _ = distribution(side.values, owned)
    shared["coverage"] = shared["area_m2"] / full["area_m2"]
    return full, shared


def compare(a, b, role, *, threshold_k=None, limit_c=None, reverse=False):
    import shapely as sh

    if a.phase != b.phase or (a.time_s is not None and b.time_s is not None and a.time_s != b.time_s):
        raise ValueError("VIZ_TIME_OR_PHASE_MISMATCH")
    if len(a.points_m[0]) != len(b.points_m[0]):
        raise ValueError("VIZ_PLANE_MISMATCH")
    if len(a.points_m[0]) == 3:
        if a.normal is None or b.normal is None:
            raise ValueError("VIZ_PLANE_REQUIRED")
        frame = plane_basis(a.normal)
        normal = np.cross(*frame.T)
        scale = max(np.abs(a.points_m).max(), np.abs(b.points_m).max())
        if (
            not np.array_equal(frame, plane_basis(b.normal))
            or abs((np.array(a.points_m[0]) - b.points_m[0]) @ normal) > 128 * np.finfo(float).eps * scale
        ):
            raise ValueError("VIZ_PLANE_MISMATCH")
    left, right = selected(a, role), selected(b, role)
    if left.role != right.role:
        raise ValueError("VIZ_MATERIAL_MISMATCH")
    common = left.surface.intersection(right.surface)
    if not common.area > 0:
        raise ValueError("VIZ_NO_COMMON_AREA")
    x, y = left.polygons, right.polygons
    if len(x) == len(y) and sh.equals_exact(x, y, 0).all():
        i = j = np.arange(len(x))
        pieces = x
        candidates = len(x)
    else:
        candidates, parts = 0, []
        blocks = _intersections(y, x, True) if reverse else _intersections(x, y, False)
        for rows, columns, shapes, count in blocks:
            candidates += count
            if len(rows):
                parts.append((rows, columns, shapes))
        if not parts:
            raise ValueError("VIZ_COVERAGE_DRIFT")
        i, j, pieces = (np.concatenate(group) for group in zip(*parts))
        if reverse:
            i, j = j, i
    order = np.lexsort((j, i, right.ids[j], left.ids[i]))
    i, j, pieces = i[order], j[order], pieces[order]
    area = sh.area(pieces)
    total = math.fsum(area)
    if not math.isclose(total, common.area, rel_tol=1e-8):
        raise ValueError("VIZ_COVERAGE_DRIFT")
    native, shared = zip(_marginal(left, i, area, common), _marginal(right, j, area, common))
    diff = right.values[j] - left.values[i]
    mean = math.fsum(diff * area) / total
    if not math.isclose(mean, shared[1]["mean"] - shared[0]["mean"], abs_tol=1e-10, rel_tol=1e-10):
        raise ValueError("VIZ_MEAN_DELTA_DRIFT")

    def fractions(t):
        return dict(
            warmer=math.fsum(area[diff > t]) / total,
            cooler=math.fsum(area[diff < -t]) / total,
            equal=math.fsum(area[abs(diff) <= t]) / total,
        )

    p95 = shared[1]["p95"] - shared[0]["p95"]
    stats = dict(
        unit="degC",
        difference_unit="K",
        direction="candidate_minus_baseline",
        area_m2=total,
        area_residual_m2=abs(common.area - total),
        pieces=len(area),
        native=list(native),
        common=list(shared),
        role=list(left.role),
        mean_delta=mean,
        p95_difference=p95,
        delta_p95=distribution(diff, area)[0]["p95"],
        fractions=fractions(0),
        opposing_trends=bool(mean * p95 < 0),
        excluded_peaks=[all(p["fraction"] == 0 for p in row["peaks"]) for row in native],
        time_verified=a.time_s is not None and a.time_s == b.time_s,
        time_s=[a.time_s, b.time_s],
        phase=a.phase,
        interpretation="descriptive",
        conditions_verified=False,
    )
    if threshold_k is not None:
        stats.update(tolerance_k=threshold_k, tolerance_fractions=fractions(threshold_k))
    if limit_c is not None:
        stats.update(
            limit_degC=limit_c,
            above_limit_m2=[
                math.fsum(area[values > limit_c]) for values in (left.values[i], right.values[j])
            ],
        )
    return Overlay((left, right), i, j, area, pieces, diff, stats, candidates)

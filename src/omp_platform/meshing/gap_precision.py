"""Exact source-number decisions for the already detected planar channels."""

from __future__ import annotations

import hashlib
import json
import math
import struct
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import cmp_to_key
from itertools import pairwise

from .intent_compiler import MeshError


def _unknown():
    raise MeshError("MESH_GAP_UNKNOWN")


class _Number(str):
    """Retain JSON numeric tokens without interpreting user strings as numbers."""


def _literal(token):
    # Bound both coefficient and exponent *before* materializing powers of ten.
    # The ordinary JSON/model validation has already run on this same text.
    if type(token) is not _Number or len(token) > 1024:
        _unknown()
    try:
        value = Decimal(token)
    except InvalidOperation:
        _unknown()
    if not value.is_finite() or abs(value.as_tuple().exponent) > 1400:
        _unknown()
    return Fraction(value)


def _binary(value):
    if type(value) is int and value.bit_length() <= 1024:
        return Fraction(value)
    if type(value) is float and math.isfinite(value):
        return Fraction.from_float(value)
    _unknown()


@dataclass(frozen=True)
class Source:
    points: tuple
    minimum: Fraction
    maximum: Fraction
    provenance: dict


def numbers(loops, minimum, maximum, text):
    if text is None:
        raw = [loop.points for loop in loops]
        unit, convert = Fraction(1), _binary
        provenance = dict(kind="python_int_binary64", unit="m")
    else:
        doc = json.loads(text.lstrip("\ufeff"), parse_int=_Number, parse_float=_Number)
        sizing = doc["mesh_intent"]["sizing"]
        minimum, maximum = sizing["min_size_m"], sizing["max_size_m"]
        name = doc["source"]["coord_unit"].strip()
        unit = {"m": Fraction(1), "mm": Fraction(1, 1000), "in": Fraction(127, 5000)}[name]
        raw = [item["points"] for item in doc.get("geometry", doc)["loops"]]
        convert = _literal
        provenance = dict(kind="json_decimal", unit=name, text_sha256=hashlib.sha256(text.encode()).hexdigest())
    low, high = convert(minimum), convert(maximum)
    if not 0 < low <= high:
        raise MeshError("MESH_INVALID_SIZE")
    rings = []
    for ring, loop in zip(raw, loops, strict=True):
        points = []
        for point, actual in zip(ring, loop.points, strict=True):
            if len(point) != 2:
                raise MeshError("MESH_INVALID_LOOP")
            exact = tuple(convert(x)*unit for x in point)
            if any(x and not y for x, y in zip(exact, actual)):
                _unknown()
            points.append(exact)
        if points and points[0] != points[-1]:
            raise MeshError("MESH_INVALID_LOOP")
        rings.append(tuple(points))
    return Source(tuple(rings), low, high, provenance)


def _sub(p, q):
    return p[0]-q[0], p[1]-q[1]


def _dot(p, q):
    return p[0]*q[0]+p[1]*q[1]


def _cross(p, q):
    return p[0]*q[1]-p[1]*q[0]


def _sign(x):
    return (x > 0)-(x < 0)


def _radical(x, y, radicand):
    """Sign of x sqrt(radicand) + y. Square only opposing terms."""
    if not x or not y or _sign(x) == _sign(y):
        return _sign(x or y)
    return _sign(x)*_sign(x*x*radicand-y*y)


class _Channel:
    def __init__(self, source, gap):
        self.points = source.points
        self.walls = gap["sides"]
        self.refs = []
        self.edges = set()
        for side in self.walls:
            i, ids = side["ring"], side["indices"]
            self.refs.append(((i, ids[0]), (i, ids[-1]+1)))
            self.edges.update((i, j) for j in ids)
        (p, q), (r, s) = self.refs
        self.u = _sub(self.point(q), self.point(p))
        self.v = _sub(self.point(s), self.point(r))
        self.a, self.b = _dot(self.u, self.u), _dot(self.v, self.v)
        if _dot(self.u, self.v) < 0:
            self.v = -self.v[0], -self.v[1]
        self.d = _dot(self.u, self.v)
        if self.d <= 0:
            _unknown()
        self.root = self.a*self.b
        # A side merged by the detector may only be approximately straight
        # in the submitted numbers. Bound its transverse displacement by
        # twice its distance to the chord (the bisector tilt is <= 7.5 deg).
        self.deviation = 0
        for (start, _), side, axis in zip(self.refs, self.walls, (self.u, self.v)):
            origin = self.point(start)
            errors = (abs(_cross(axis, _sub(self.point((start[0], j)), origin))) for j in side["indices"])
            self.deviation += 2*max(errors)/max(map(abs, axis))
        self.direction = _sign(_cross(self.walls[0]["tangent"], gap["normal"]))
        self.key = cmp_to_key(self.order)

    def point(self, ref):
        return self.points[ref[0]][ref[1]]

    def order(self, left, right):
        return self.project_sign(_sub(self.point(left), self.point(right)))

    def project_sign(self, delta):
        # Project onto u/sqrt(a) + v/sqrt(b), omitting a positive factor.
        return _radical(_dot(delta, self.u), self.a*_dot(delta, self.v), self.root)

    def distances(self, p):
        (left, _), (right, _) = self.refs
        return (self.direction*_cross(self.u, _sub(p, self.point(left))),
                -self.direction*_cross(self.v, _sub(p, self.point(right))))

    def _shadows(self, lo, hi):
        for i, ring in enumerate(self.points):
            for j, (p, q) in enumerate(pairwise(ring)):
                if (i, j) in self.edges:
                    continue
                left, right = sorted(((i, j), (i, j+1)), key=self.key)
                if self.order(right, lo) <= 0 or self.order(left, hi) >= 0:
                    continue
                # Clip to both open inward half-planes in segment parameter.
                # Crossings through a wall in the common projection would
                # contradict the ring check. Only original vertices may cut it.
                lower, upper = 0, 1
                for x, y in zip(self.distances(p), self.distances(q)):
                    if max(x, y) <= 0:
                        upper = 0
                    elif x < 0:
                        lower = max(lower, x/(x-y))
                    elif y < 0:
                        upper = min(upper, x/(x-y))
                if lower >= upper:
                    continue
                # An edge can enter the infinite strip outside both finite
                # walls. Test the common projection before accepting its shadow.
                clipped = [tuple(x+t*(y-x) for x, y in zip(p, q)) for t in (lower, upper)]
                if (any(self.project_sign(_sub(z, self.point(lo))) > 0 for z in clipped)
                        and any(self.project_sign(_sub(z, self.point(hi))) < 0 for z in clipped)):
                    yield max(lo, left, key=self.key), min(hi, right, key=self.key)

    def events(self, gap):
        # Re-run common projection and shadow union in exact order. Floating
        # stations are used only to associate a unique interval with this gap.
        (lo, hi), other = self.refs
        a, b = sorted(other, key=self.key)
        lo, hi = max(lo, a, key=self.key), min(hi, b, key=self.key)
        if self.order(lo, hi) >= 0:
            _unknown()
        start = lo
        matches = []
        shadows = sorted(self._shadows(lo, hi), key=lambda pair: self.key(pair[0]))
        origin = self.point(self.refs[0][0])

        def station(ref):
            return _dot(tuple(map(float, _sub(self.point(ref), origin))), gap["tangent"])

        for end, after in shadows + [(hi, hi)]:
            if self.order(start, end) < 0 and all(
                abs(station(ref)-s) <= gap["width_error_m"]
                for ref, s in zip((start, end), gap["projection"])
            ):
                matches.append((start, end))
            start = max(start, after, key=self.key)
        if len(matches) != 1:
            _unknown()
        return matches[0]

    def coefficients(self, ref):
        # g^2 = (x sqrt(ab) + y)/(sqrt(ab) + d) in the bisector frame.
        a, c = self.distances(self.point(ref))
        if a < 0 or c < 0 or not (a or c):
            _unknown()
        return 2*(a*a/self.a+c*c/self.b), 4*a*c

    def qualify(self, gap):
        # d^2 / (ab) >= cos^2(15 degrees) = (2 + sqrt(3))/4.
        if _radical(-self.root, 4*self.d**2-2*self.root, 3) < 0:
            return None
        events = self.events(gap)
        start, end = map(self.coefficients, events)
        index = int(_radical(*_sub(start, end), self.root) > 0)
        # L is the projection of the original event separation onto the
        # bisector. L^2 and both g^2 share the positive denominator sqrt(ab)+d.
        delta = _sub(self.point(events[1]), self.point(events[0]))
        p, q = _dot(delta, self.u), _dot(delta, self.v)
        lx, ly = (p*p/self.a+q*q/self.b)/2, p*q
        wide_x, wide_y = (end, start)[index]
        if _radical(lx-4*wide_x, ly-4*wide_y, self.root) < 0:
            return None
        gap["events"] = [dict(ring=i, vertex=j) for i, j in events]
        gap["narrow_event"] = index
        x, y = (start, end)[index]

        def compare(boundary):
            square = boundary*boundary
            return _radical(x-square, y-square*self.d, self.root)

        return compare, self.deviation


def qualify(source, gap):
    if gap["width_error_m"] > 1e-7*gap["g_min"]:
        _unknown()
    return _Channel(source, gap).qualify(gap)


def executable_bounds(source, minimum, maximum):
    """Round inward only for a genuine interval, preserving single-size requests."""
    if source.minimum != source.maximum:
        minimum, maximum = float(minimum), float(maximum)
        if Fraction(minimum) < source.minimum:
            minimum = math.nextafter(minimum, math.inf)
        if Fraction(maximum) > source.maximum:
            maximum = math.nextafter(maximum, -math.inf)
        if not source.minimum <= Fraction(minimum) <= Fraction(maximum) <= source.maximum:
            _unknown()
    return minimum, maximum


def _representable(compare, count, minimum, maximum):
    """Bracket g/N by adjacent binary64 values without evaluating any roots."""
    if minimum == maximum:
        _unknown()

    def bits(value):
        return struct.unpack(">Q", struct.pack(">d", value))[0]

    def number(value):
        return struct.unpack(">d", struct.pack(">Q", value))[0]

    lo, hi = bits(minimum), bits(maximum)
    while hi-lo > 1:
        mid = (lo+hi)//2
        if compare(count*Fraction(number(mid))) >= 0:
            lo = mid
        else:
            hi = mid
    left, right = number(lo), number(hi)
    if right == maximum:
        # Strictly below H. Never round back up into the background strategy.
        return math.nextafter(maximum, -math.inf)
    midpoint = count*(Fraction(left)+Fraction(right))/2
    sign = compare(midpoint)
    return right if sign > 0 or (not sign and hi%2 == 0) else left


def target(source, gap, count, minimum, maximum, qualified):
    compare, error = qualified

    def decision(size):
        boundary = count*size
        if error and compare(max(0, boundary-error)) != compare(boundary+error):
            _unknown()
        return dict(relation={-1: "below", 0: "equal", 1: "above"}[compare(boundary)],
                    numerator=str(boundary.numerator), denominator=str(boundary.denominator))

    low = decision(source.minimum)
    high = low if source.minimum == source.maximum else decision(source.maximum)
    gap["size_comparison"] = dict(method="rational_bisector", minimum=low, maximum=high)
    if low["relation"] == "below":
        raise MeshError("MESH_GAP_SIZE_CONFLICT")
    if high["relation"] != "below":
        return maximum
    if low["relation"] == "equal":
        return minimum
    # A background value rounded down into the interval is itself a
    # refinement. Do not force another ULP down when it is already legal.
    upper = float(source.maximum)
    if minimum >= upper:
        _unknown()
    return min(maximum, _representable(compare, count, minimum, upper))

"""Pinned reductions of CFD probe pressures for comparison with a physical instrument."""
from __future__ import annotations

from hashlib import sha256
import json
import math
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


Key = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}$")]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
Positive = Annotated[float, Field(gt=0)]
Vector = Annotated[list[float], Field(min_length=3, max_length=3)]


class _Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)


def _unique(values, reason):
    if len(values) != len(set(values)):
        raise ValueError(reason)


def _samples(pressures, expected):
    if (not isinstance(pressures, dict) or pressures.keys() != set(expected)
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in pressures.values())):
        raise ValueError("incomplete_or_invalid_probe_pressures")


class Ring(_Strict):
    station_sha256: Digest
    z_m: float
    tap_station_sha256s: list[Digest] = Field(min_length=1)


def _intercept(rows, pressures):
    """Unweighted straight-line fit to reduced static ring pressures on one side."""
    z = [r.z_m for r in rows]
    p = [pressures[r.station_sha256] for r in rows]
    x0, y0 = math.fsum(z)/len(z), math.fsum(p)/len(p)
    variance = math.fsum((x-x0)**2 for x in z)
    if not math.isfinite(variance) or variance <= 0:
        raise ValueError("ill_conditioned_pressure_fit")
    slope = math.fsum((x-x0)*(y-y0) for x,y in zip(z,p,strict=True))/variance
    return y0 - x0*slope


class RingLoss(_Strict):
    """Signed pressure loss at a shared, pre-registered fitting datum z = 0."""

    method: Literal["static_ring_ols"]
    target: Key
    rings: list[Ring] = Field(min_length=6)

    @model_validator(mode="after")
    def check_layout(self):
        z = [r.z_m for r in self.rings]
        if (z != sorted(set(z)) or 0 in z or not z[2] < 0 < z[-3]):
            raise ValueError("require_ordered_pressure_rings_on_both_sides")
        _unique(self.stations(), "duplicate_pressure_station")
        return self

    def ring_ids(self):
        return [r.station_sha256 for r in self.rings]

    def stations(self):
        return self.ring_ids() + [key for r in self.rings for key in r.tap_station_sha256s]

    def targets(self):
        return {self.target: ("pressure_drop", self.ring_ids())}

    def reduce(self, pressures):
        _samples(pressures, self.ring_ids())
        try:
            value = (_intercept([r for r in self.rings if r.z_m < 0], pressures)
                     - _intercept([r for r in self.rings if r.z_m > 0], pressures))
        except OverflowError as exc:
            raise ValueError("unrepresentable_pressure_fit") from exc
        if not math.isfinite(value):
            raise ValueError("nonfinite_pressure_drop")
        return {self.target: value}


class Probe(_Strict):
    station_sha256: Digest
    position_m: Vector
    area_m2: Positive


class PitotPlane(_Strict):
    target: Key
    station_sha256: Digest
    center_m: Vector
    normal: Vector
    area_m2: Positive
    points: list[Probe] = Field(min_length=1)

    @model_validator(mode="after")
    def check_points(self):
        if not math.isclose(math.hypot(*self.normal), 1., rel_tol=1.e-10):
            raise ValueError("invalid_plane_normal")
        radius = math.sqrt(self.area_m2/math.pi)
        if (any(p.area_m2 > self.area_m2 for p in self.points) or
                not math.isclose(math.fsum(p.area_m2/self.area_m2 for p in self.points), 1., rel_tol=1.e-9)):
            raise ValueError("incomplete_pitot_quadrature")
        for p in self.points:
            delta = [x-y for x,y in zip(p.position_m,self.center_m,strict=True)]
            if (not math.hypot(*delta) <= radius*(1+1.e-9)
                    or abs(math.fsum(x*y for x,y in zip(delta,self.normal,strict=True))) > radius*1.e-9):
                raise ValueError("probe_outside_disk")
        return self


class PitotSplit(_Strict):
    """Incompressible total-minus-ambient pressure sampled on round outlet traverses."""

    method: Literal["pitot_area_split"]
    density_kg_m3: Positive
    published_increment: float = Field(ge=0, le=1)
    planes: list[PitotPlane] = Field(min_length=2)

    @model_validator(mode="after")
    def check_layout(self):
        _unique(self.stations(), "duplicate_pressure_station")
        _unique([plane.target for plane in self.planes], "duplicate_split_target")
        _unique([tuple(plane.center_m) for plane in self.planes], "duplicate_plane")
        _unique([tuple(p.position_m) for plane in self.planes for p in plane.points], "duplicate_probe")
        return self

    def stations(self):
        return ([plane.station_sha256 for plane in self.planes]
                + [p.station_sha256 for plane in self.planes for p in plane.points])

    def targets(self):
        ids = [p.station_sha256 for p in self.planes]
        return {p.target: ("split", [key, *(k for k in ids if k != key)])
                for key,p in zip(ids,self.planes,strict=True)}

    def check_published(self, fractions):
        # Use only the declared rounding interval, without widening it by uncertainty.
        if self.published_increment:
            for value in fractions:
                ticks = value/self.published_increment
                if not math.isfinite(ticks) or abs(ticks-round(ticks)) > 1.e-8:
                    raise ValueError("published_increment_mismatch")
        half = self.published_increment/2
        if (len(fractions) != len(self.planes) or not all(0 <= v <= 1 for v in fractions)
                or math.fsum(max(0., v-half) for v in fractions) > 1+1.e-12
                or math.fsum(min(1., v+half) for v in fractions) < 1-1.e-12):
            raise ValueError("inconsistent_published_split")

    def reduce(self, pressures):
        _samples(pressures, [p.station_sha256 for plane in self.planes for p in plane.points])
        if any(v < 0 for v in pressures.values()):
            raise ValueError("negative_pitot_head")
        def discharge(point):
            head = pressures[point.station_sha256]
            value = point.area_m2 * math.sqrt(2*head/self.density_kg_m3)
            if not math.isfinite(value) or (head > 0 and value == 0):
                raise ValueError("unrepresentable_discharge")
            return value

        try:
            flows = {plane.target: math.fsum(map(discharge, plane.points)) for plane in self.planes}
            total = math.fsum(flows.values())
        except OverflowError as exc:
            raise ValueError("unrepresentable_discharge") from exc
        if not math.isfinite(total) or total <= 0:
            raise ValueError("invalid_total_discharge")
        fractions = {k: value/total for k,value in flows.items()}
        if any(value > 0 and fractions[k] == 0 for k,value in flows.items()):
            raise ValueError("unrepresentable_fraction")
        return fractions


Instrument = Annotated[RingLoss | PitotSplit, Field(discriminator="method")]


def definition_sha256(instrument, target, protocol_sha256):
    """Bind numerator, station order, all weights and the trial protocol to a target."""
    body = dict(version=1, instrument=instrument.model_dump(mode="json"),
                target=target, protocol_sha256=protocol_sha256)
    return sha256(json.dumps(body, sort_keys=True, separators=(",",":"), allow_nan=False).encode()).hexdigest()

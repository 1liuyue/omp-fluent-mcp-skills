"""Compile explicitly located, signed velocity probes in a rectangular duct bend."""
from __future__ import annotations

from typing import Literal

from pydantic import Field, model_validator

from ..geometry.bend import BendFrame
from .velocity_probes import Digest, Key, ProbePlan, VelocityPoint, _Strict


class Location(_Strict):
    radial_fraction: float = Field(gt=0, lt=1)
    span_half_widths: float = Field(gt=-1, lt=1)
    component: Literal["axial", "radial", "span"]


class Station(_Strict):
    role: Literal["input", "evaluation"]
    angle_deg: float
    tangent_offset_m: float
    points: dict[Key, Location]

    @model_validator(mode="after")
    def partition(self):
        if bool(self.points) != (self.role == "evaluation"):
            raise ValueError("only_evaluation_stations_require_points")
        return self


class BendSurvey(_Strict):
    snapshot_sha256: Digest
    frame: BendFrame
    clearance_m: float = Field(gt=0)
    stations: dict[Digest, Station] = Field(min_length=1)

    def compile(self):
        """No mirroring, gridding, or inference of experimental values or missing components."""
        points = {}
        locations = set()
        frame = self.frame
        for digest, station in self.stations.items():
            position = (station.angle_deg, station.tangent_offset_m)
            if position in locations:
                raise ValueError("duplicate_physical_station")
            locations.add(position)
            center, axes = frame.section(*position)
            along = station.tangent_offset_m
            if station.points and ((station.angle_deg == 0 and frame.upstream_m+along <= self.clearance_m)
                    or (station.angle_deg == frame.turn_deg and frame.downstream_m-along <= self.clearance_m)):
                raise ValueError("insufficient_port_clearance")
            for key, point in station.points.items():
                if key in points:
                    raise ValueError("duplicate_probe_key")
                radial = (point.radial_fraction-.5)*frame.depth_m
                span = point.span_half_widths*frame.width_m/2
                if min(frame.depth_m/2-abs(radial), frame.width_m/2-abs(span)) <= self.clearance_m:
                    raise ValueError("insufficient_wall_clearance")
                xyz = center + radial*axes["radial"] + span*axes["span"]
                points[key] = VelocityPoint(station_sha256=digest, xyz_m=xyz.tolist(),
                                            direction=axes[point.component].tolist(), unit="m/s",
                                            clearance_m=self.clearance_m, reduction="cell_constant_component")
        return ProbePlan(snapshot_sha256=self.snapshot_sha256, points=points)

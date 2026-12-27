"""Local coordinates for a rectangular bend, with outward radius and signed span."""
from __future__ import annotations

import math
from typing import Annotated

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

Vector = Annotated[list[float], Field(min_length=3, max_length=3)]


class BendFrame(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
    start_center_m: Vector
    initial_tangent: Vector
    initial_outward: Vector
    positive_span: Vector
    center_radius_m: float = Field(gt=0)
    turn_deg: float = Field(gt=0, le=180)
    depth_m: float = Field(gt=0)
    width_m: float = Field(gt=0)
    upstream_m: float = Field(ge=0)
    downstream_m: float = Field(ge=0)

    @model_validator(mode="after")
    def validate_frame(self):
        axes = np.array([self.initial_tangent, self.initial_outward, self.positive_span])
        if not np.allclose(axes @ axes.T, np.eye(3), atol=1.e-12, rtol=0):
            raise ValueError("orthonormal_bend_axes_required")
        if self.depth_m >= 2*self.center_radius_m:
            raise ValueError("nonpositive_inner_radius")
        return self

    def section(self, angle_deg, offset_m):
        if (not 0 <= angle_deg <= self.turn_deg or not -self.upstream_m <= offset_m <= self.downstream_m
                or (offset_m < 0 and angle_deg != 0) or (offset_m > 0 and angle_deg != self.turn_deg)):
            raise ValueError("station_outside_bend_or_tangents")
        angle = math.radians(angle_deg)
        c, s = math.cos(angle), math.sin(angle)
        t0, n0 = np.array(self.initial_tangent), np.array(self.initial_outward)
        outward = c*n0 + s*t0
        tangent = c*t0 - s*n0
        # Use the half-angle expression for cos(angle)-1 near the upstream tangent.
        delta = s*t0 - 2*math.sin(angle/2)**2*n0
        center = self.start_center_m + self.center_radius_m*delta + offset_m*tangent
        return center, dict(axial=tangent, radial=outward, span=np.array(self.positive_span))

"""Typed PostOp nodes. Observation names form the edges of the DAG."""
from typing import Annotated, Literal, Self

from pydantic import Field, PositiveFloat, model_validator

from .schema import Direction, Name, NamedExpressionSpec, StrictModel, Vector


class RoleTarget(StrictModel):
    kind: Literal["region", "boundary", "interface", "entity_group"]
    role: Name


class Plane(StrictModel):
    kind: Literal["plane"]
    origin_m: Vector
    normal: Direction


class IsoSurface(StrictModel):
    kind: Literal["iso-surface"]
    field: Name
    value: float


class ClipVolume(StrictModel):
    kind: Literal["clip-volume"]
    planes: list[Plane] = Field(min_length=1)


class Line(StrictModel):
    kind: Literal["line"]
    start_m: Vector
    end_m: Vector
    samples: int = Field(ge=2)


class Probe(StrictModel):
    kind: Literal["point"]
    position_m: Vector


class Streamline(StrictModel):
    kind: Literal["streamline"]
    seeds_m: list[Vector] = Field(min_length=1)


Target = Annotated[
    RoleTarget | Plane | IsoSurface | ClipVolume | Line | Probe | Streamline, Field(discriminator="kind")
]


class FieldSpec(StrictModel):
    kind: Literal["standard", "cff-svar"]
    name: Name


class ObservationSpec(StrictModel):
    target: Target
    field: FieldSpec | NamedExpressionSpec
    reduction: Literal[
        "sample", "area-average", "mass-average", "volume-average", "integral", "flux",
        "min", "max", "quantile", "force-coefficient", "moment-coefficient",
    ]
    quantile: float | None = Field(default=None, ge=0, le=1)
    direction: Direction | None = None
    moment_center_m: Vector | None = None
    per_zone: bool = False
    reference_target: Target | None = None
    temporal: Literal["time-series", "fft", "phase-average"] | None = None
    period_s: PositiveFloat | None = None
    monitor_tol: PositiveFloat | None = None
    depends_on: list[Name] = []

    @model_validator(mode="after")
    def parameters(self) -> Self:
        if (self.quantile is not None) != (self.reduction == "quantile"):
            raise ValueError("quantile reduction requires a quantile")
        if self.reduction.endswith("-coefficient") and self.direction is None:
            raise ValueError("coefficient requires direction")
        if self.reduction == "moment-coefficient" and self.moment_center_m is None:
            raise ValueError("moment requires a center")
        if self.temporal == "phase-average" and self.period_s is None:
            raise ValueError("phase-average requires period_s")
        return self

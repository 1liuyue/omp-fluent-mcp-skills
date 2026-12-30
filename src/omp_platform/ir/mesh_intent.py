"""Declarative meshing inputs, independent of a runtime workflow."""
from typing import Annotated, Literal, Self

from pydantic import Field, PositiveFloat, PositiveInt, model_validator

from .schema import Direction, Name, NativeSettingOp, StrictModel, Vector


class CappingSpec(StrictModel):
    labels: list[Name] = Field(min_length=1)
    zone_type: Name


class RegionRule(StrictModel):
    pattern: Name
    action: Literal["fluid", "solid", "discard"]


class Box(StrictModel):
    kind: Literal["box"]
    minimum_m: Vector
    maximum_m: Vector

    @model_validator(mode="after")
    def extent(self) -> Self:
        if any(a >= b for a, b in zip(self.minimum_m, self.maximum_m)):
            raise ValueError("empty box")
        return self


class Sphere(StrictModel):
    kind: Literal["sphere"]
    center_m: Vector
    radius_m: PositiveFloat


class Cylinder(StrictModel):
    kind: Literal["cylinder"]
    center_m: Vector
    radius_m: PositiveFloat
    axis: Direction
    height_m: PositiveFloat


class Labels(StrictModel):
    kind: Literal["boi_body", "face_labels", "edge_labels"]
    labels: list[Name] = Field(min_length=1)


class LocalSizing(StrictModel):
    target: Annotated[Box | Sphere | Cylinder | Labels, Field(discriminator="kind")]
    size_m: PositiveFloat


class SizingSpec(StrictModel):
    min_size_m: PositiveFloat
    max_size_m: PositiveFloat
    curvature_angle_deg: PositiveFloat | None = None
    cells_per_gap: PositiveInt | None = None
    local: list[LocalSizing] = []

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if self.min_size_m > self.max_size_m:
            raise ValueError("invalid mesh size range")
        return self


class BoundaryLayerSpec(StrictModel):
    walls: list[Name] = Field(min_length=1)
    first_height_m: PositiveFloat
    layers: PositiveInt
    growth_rate: PositiveFloat
    target_y_plus: PositiveFloat | None = None


class MeshingOp(NativeSettingOp):
    stage: Name


from ..tx.spec_fields import MeshRecipe


class MeshIntentSpec(StrictModel):
    recipe: MeshRecipe | None = None
    backend: Literal["fluent-watertight", "fluent-ftm", "gmsh", "external-import"]
    domain_extraction: Literal[
        "direct_fluid", "extract_internal_void", "external_enclosure",
        "multi_region_assembly", "fluid_and_solid_with_capping", "dirty_cad_wrap",
    ]
    capping: dict[Name, CappingSpec] = {}
    discard_dead_zones: bool = True
    region_rules: list[RegionRule] = []
    sizing: SizingSpec | None = None
    boundary_layers: list[BoundaryLayerSpec] = []
    native_meshing_ops: list[MeshingOp] = []

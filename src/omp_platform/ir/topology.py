"""Role graph and concrete mesh selectors."""
from typing import Annotated, Literal, Self

from pydantic import Field, NonNegativeFloat, PositiveFloat, model_validator

from .schema import Direction, Name, NamedExpressionRef, StrictModel, Vector

ResistanceItem = NonNegativeFloat | NamedExpressionRef
Resistance = Annotated[list[ResistanceItem], Field(min_length=2, max_length=3)]


class PorousSpec(StrictModel):
    viscous_resistance_m2: Resistance
    inertial_resistance_m: Resistance
    principal_axes: list[Direction] = Field(default_factory=list, max_length=3)
    laminar_zone: bool = False
    thermal_non_equilibrium: bool = False


class MotionSpec(StrictModel):
    kind: Literal["mrf", "sliding", "dynamic"]
    axis: Direction | None = None
    origin_m: Vector | None = None
    angular_speed_rad_s: float | None = None
    velocity_m_s: Vector | None = None

    @model_validator(mode="after")
    def rotation(self) -> Self:
        if self.angular_speed_rad_s is not None and self.axis is None:
            raise ValueError("rotation requires an axis")
        if self.kind != "dynamic" and self.angular_speed_rad_s is None and self.velocity_m_s is None:
            raise ValueError("motion requires velocity")
        return self


class RegionSpec(StrictModel):
    kind: Literal["fluid", "solid"]
    zone: Name
    material: Name
    physics_scope: list[Name] | None = None
    porous: PorousSpec | None = None
    motion: MotionSpec | None = None


class InterfaceSpec(StrictModel):
    kind: Literal["thermal-contact", "fluid-continuity", "sliding-mesh", "overset"]
    regions: list[Name] = Field(min_length=2, max_length=2)
    zones: list[Name] = Field(min_length=1, max_length=2)
    conformal: bool
    contact_resistance_m2_k_w: NonNegativeFloat | None = None

    @model_validator(mode="after")
    def sides(self) -> Self:
        if self.regions[0] == self.regions[1] or (not self.conformal and len(self.zones) != 2):
            raise ValueError("invalid interface sides")
        if self.contact_resistance_m2_k_w is not None and self.kind != "thermal-contact":
            raise ValueError("contact resistance requires thermal-contact")
        return self


def periodic_shadow_name(primary: str) -> str:
    return f"{primary}-shadow"


class PeriodicPairSpec(StrictModel):
    kind: Literal["translational", "rotational"]
    zone: Name
    shadow_zone: Name | None = None
    translation_m: Direction | None = None
    axis: Direction | None = None
    origin_m: Vector | None = None
    angle_deg: float | None = None

    @model_validator(mode="after")
    def transform(self) -> Self:
        if self.kind == "translational" and any(x is not None for x in (self.axis, self.origin_m, self.angle_deg)):
            raise ValueError("translation cannot specify rotation")
        if self.kind == "rotational" and self.translation_m is not None:
            raise ValueError("rotation cannot specify translation")
        if self.shadow_zone is None:
            self.shadow_zone = periodic_shadow_name(self.zone)
        if self.shadow_zone == self.zone:
            raise ValueError("periodic sides must differ")
        return self


class EntityGroupSpec(StrictModel):
    pattern: Name | None = None
    zones: list[Name] | None = Field(default=None, min_length=1)
    region: Name | None = None
    zone_type: Name | None = None

    @model_validator(mode="after")
    def selector(self) -> Self:
        if sum(x is not None for x in (self.pattern, self.zones, self.region)) != 1:
            raise ValueError("choose exactly one group selector")
        if self.region and not self.zone_type:
            raise ValueError("region selector requires zone_type")
        return self


class TopologySpec(StrictModel):
    regions: dict[Name, RegionSpec] = Field(min_length=1)
    interfaces: dict[Name, InterfaceSpec] = {}
    mesh_interfaces_mode: Literal["explicit", "prepaired-nci"] = "explicit"
    periodic_pairs: dict[Name, PeriodicPairSpec] = {}
    entity_groups: dict[Name, EntityGroupSpec] = {}

"""Strict, offline CaseGraph v4 input vocabulary. All bare physical scalars are SI."""
from __future__ import annotations

import math
import re
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator, BaseModel, ConfigDict, Field, NonNegativeFloat, PositiveFloat,
    PositiveInt, StringConstraints, field_validator, model_validator,
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, str_strip_whitespace=True)


Name = Annotated[str, StringConstraints(min_length=1)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9_]*$")]
Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Vector = Annotated[list[float], Field(min_length=3, max_length=3)]


def require_direction(v: list[float]) -> list[float]:
    if not any(v):
        raise ValueError("zero direction")
    return v


Direction = Annotated[Vector, AfterValidator(require_direction)]


def _integer_literal(value):
    # Pydantic Literal compares by equality and would otherwise accept 4.0.
    if type(value) is not int:
        raise ValueError("expected integer literal")
    return value


class FileRef(StrictModel):
    rel_path: Name
    sha256: Digest

    @field_validator("rel_path")
    @classmethod
    def relative(cls, path: str) -> str:
        if any(c in ":\\" or not c.isprintable() for c in path) or any(
            not part or part.endswith((" ", ".")) for part in path.split("/")
        ):
            raise ValueError("expected confined relative path")
        return path


class QuantitySpec(StrictModel):
    value: float
    unit: Name

    def length_m(self) -> float:
        factors = {"m": 1., "mm": .001, "cm": .01, "in": .0254}
        if self.unit not in factors or self.value * factors[self.unit] <= 0:
            raise ValueError("expected positive length")
        return self.value * factors[self.unit]


Transition = Literal["steady_to_transient", "bc_expression_update", "mesh_interpolation_restart", "model_upgrade"]


class SourceSpec(FileRef):
    cell_count: PositiveInt | None = None
    kind: Literal["cad", "mesh", "case", "case_data"]
    data_rel_path: Name | None = None
    data_sha256: Digest | None = None
    dimension: Literal[2, 3]
    two_dim_space: Literal["planar", "axisymmetric"] | None = None
    planar_depth: QuantitySpec | None = None
    reference_depth: QuantitySpec | None = None
    planar_depth_m: PositiveFloat | None = None
    reference_depth_m: PositiveFloat | None = None
    coord_unit: Literal["m", "mm", "in"]
    allowed_transitions: list[Transition] | None = None
    _dimension = field_validator("dimension", mode="before")(_integer_literal)

    @model_validator(mode="after")
    def check_source(self) -> Self:
        if self.kind in ("case", "case_data") and self.coord_unit != "m":
            raise ValueError("case coordinates must be metres")
        if self.kind == "case_data":
            if not self.data_rel_path or not self.data_sha256 or self.data_rel_path == self.rel_path:
                raise ValueError("case_data requires distinct data_rel_path and data_sha256")
            self.relative(self.data_rel_path)
            ops = self.allowed_transitions or []
            if len(set(ops)) != len(ops):
                raise ValueError("duplicate transition")
        elif any(v is not None for v in (self.data_rel_path, self.data_sha256, self.allowed_transitions)):
            raise ValueError("restart fields require case_data")
        if (self.dimension == 2) != (self.two_dim_space is not None):
            raise ValueError("two_dim_space required exclusively for 2D")
        for name in ("planar_depth", "reference_depth"):
            quantity, metres = getattr(self, name), getattr(self, name + "_m")
            if self.two_dim_space != "planar":
                if quantity is not None or metres is not None:
                    raise ValueError("depth only applies to planar sources")
            elif (quantity is None) == (metres is None):
                raise ValueError(f"supply exactly one of {name}, {name}_m")
            elif quantity is not None:
                setattr(self, name + "_m", quantity.length_m())
                setattr(self, name, None)
        if self.two_dim_space == "planar" and not (0 < self.integral_scale < math.inf):
            raise ValueError("invalid integral_scale")
        return self

    @property
    def integral_scale(self) -> float:
        if self.two_dim_space != "planar":
            return 1.
        return self.planar_depth_m / self.reference_depth_m


class NamedExpressionSpec(StrictModel):
    expression: Name
    unit: Name | None = None

    @field_validator("expression", mode="before")
    @classmethod
    def safe_expression(cls, value):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_ .,+*/^%()<>=!\[\]-]+", value):
            raise ValueError("unsafe expression")
        if re.search(
            r"__|rp-var|ti-menu|(?<![<>=!])=(?!=)|\b(?:import|exec|eval|open|system|scheme|tui|command)\b|[a-z_]\.",
            value, re.I,
        ):
            raise ValueError("unsafe expression")
        stack = []
        for char in value:
            if char in "([":
                stack.append(")" if char == "(" else "]")
            if char in ")]" and (not stack or stack.pop() != char):
                raise ValueError("unbalanced expression")
        if stack:
            raise ValueError("unbalanced expression")
        return value


class NamedExpressionRef(StrictModel):
    kind: Literal["expression"]
    name: Identifier


class SinusoidalLawSpec(StrictModel):
    kind: Literal["sinusoidal"]
    offset: float
    amplitude: float
    frequency_hz: PositiveFloat
    phase_rad: float = 0.


class ProfileFileRef(FileRef):
    kind: Literal["profile"]
    field: Name

    @field_validator("rel_path")
    @classmethod
    def profile(cls, path: str) -> str:
        if not path.lower().endswith(".prof"):
            raise ValueError("expected .prof")
        return path


class UdfRef(StrictModel):
    kind: Literal["udf"]
    hook: Identifier


class UdfSourceSpec(FileRef):
    hooks: dict[Identifier, Literal["DEFINE_PROFILE", "DEFINE_PROPERTY", "DEFINE_SOURCE"]] = {}

    @field_validator("rel_path")
    @classmethod
    def source_only(cls, path: str) -> str:
        if not path.lower().endswith((".c", ".h")):
            raise ValueError("UDF source must be .c or .h")
        return path


class ConstantLaw(StrictModel):
    kind: Literal["constant"]
    value: float | QuantitySpec


class GasLaw(StrictModel):
    kind: Literal["ideal-gas", "incompressible-ideal-gas", "real-gas"]
    molecular_weight_kg_kmol: PositiveFloat | None = None
    equation_of_state: Name | None = None


class BoussinesqLaw(StrictModel):
    kind: Literal["boussinesq"]
    reference_density_kg_m3: PositiveFloat
    thermal_expansion_1_k: PositiveFloat
    operating_temperature_k: PositiveFloat


class SutherlandLaw(StrictModel):
    kind: Literal["sutherland"]
    reference_viscosity_pa_s: PositiveFloat
    reference_temperature_k: PositiveFloat
    sutherland_temperature_k: PositiveFloat


class TemperaturePoint(StrictModel):
    temperature_k: PositiveFloat
    value: float


class PiecewiseLinearLaw(StrictModel):
    kind: Literal["piecewise-linear"]
    points: list[TemperaturePoint] = Field(min_length=2)

    @model_validator(mode="after")
    def increasing(self) -> Self:
        if any(a.temperature_k >= b.temperature_k for a, b in zip(self.points, self.points[1:])):
            raise ValueError("temperature nodes must strictly increase")
        return self


class PolynomialLaw(StrictModel):
    kind: Literal["polynomial"]
    coefficients: list[float] = Field(min_length=1)


class NonNewtonianLaw(StrictModel):
    kind: Literal["non-newtonian"]
    model: Literal["power-law", "carreau", "herschel-bulkley"]
    parameters: dict[Identifier, float] = Field(min_length=1)


class DatabaseLaw(StrictModel):
    kind: Literal["fluent-database"]
    name: Name


PropertyLaw = Annotated[
    ConstantLaw | GasLaw | BoussinesqLaw | SutherlandLaw | PiecewiseLinearLaw |
    PolynomialLaw | NonNewtonianLaw | DatabaseLaw | NamedExpressionRef | UdfRef,
    Field(discriminator="kind"),
]


class MaterialSpec(StrictModel):
    kind: Literal["fluid", "solid", "mixture", "particle"]
    properties: dict[Name, PropertyLaw] = Field(min_length=1)


Scalar = float | QuantitySpec | NamedExpressionRef | SinusoidalLawSpec | ProfileFileRef | UdfRef
Components = Annotated[list[Scalar], Field(min_length=2, max_length=3)]
BoundaryKind = Literal[
    "velocity-inlet", "mass-flow-inlet", "pressure-inlet", "pressure-outlet", "outflow",
    "pressure-far-field", "wall", "symmetry", "axis", "fan", "porous-jump",
]


class BoundaryTemplate(StrictModel):
    kind: BoundaryKind
    values: dict[Name, Scalar | Components] = {}
    direction: Literal["normal-scalar", "vector-components", "cylindrical-components"] | None = None
    region: Name | None = None


class BoundarySpec(BoundaryTemplate):
    zone: Name
    convert_from_kind: Literal["symmetry"] | None = None
    mass_fractions: dict[Name, float] | None = None

    @model_validator(mode="after")
    def validate_boundary(self) -> Self:
        if self.convert_from_kind and self.kind != "axis":
            raise ValueError("only symmetry to axis is supported")
        if self.mass_fractions is not None and (
            not all(0 <= x <= 1 for x in self.mass_fractions.values())
            or not math.isclose(sum(self.mass_fractions.values()), 1.)
        ):
            raise ValueError("invalid species fractions")
        return self


class BoundaryDefaultsSpec(StrictModel):
    wall: BoundaryTemplate | None = None
    symmetry: BoundaryTemplate | None = None

    @model_validator(mode="after")
    def strict_types(self) -> Self:
        if not (self.wall or self.symmetry):
            raise ValueError("empty boundary_defaults")
        for kind in ("wall", "symmetry"):
            template = getattr(self, kind)
            if template and template.kind != kind:
                raise ValueError("boundary_defaults type mismatch")
        return self


class SourceTermSpec(StrictModel):
    kind: Literal["energy", "momentum", "mass", "species"]
    region: Name
    value: Scalar | Components
    species: Name | None = None


class NativeSettingOp(StrictModel):
    path: Name
    value: bool | int | float | Name | list[bool | int | float | Name]


from ..tx.spec_fields import Monitor, TransientMonitorSpec


class ExecutionStage(StrictModel):
    monitor: Monitor | None = None
    transient_monitor: TransientMonitorSpec | None = None
    iterations: PositiveInt
    batch_iterations: PositiveInt | None = None
    time_step_s: PositiveFloat | None = None
    steps: PositiveInt | None = None
    residual_targets: dict[Name, PositiveFloat] = {}


class ExecutionSpec(StrictModel):
    under_relaxation: dict[Name, PositiveFloat] | None = None
    discretization: dict[Name, Literal["second-order", "second-order-upwind"]] = {}
    coupling: Literal["SIMPLE", "Coupled"] | None = None
    initialization: Literal["standard", "hybrid"] = "hybrid"
    transient_order: Literal[1, 2] = 2
    steady_pressure: dict[Name, NamedExpressionRef] = {}
    pseudo_time_method: Literal["off"] | None = None
    stages: list[ExecutionStage] = Field(min_length=1)
    recovery: Literal["stop", "checkpoint-retry"] = "stop"

    @field_validator("under_relaxation", mode="before")
    @classmethod
    def relaxation_range(cls, values):
        if isinstance(values, dict) and any(type(v) not in (int, float) or not 0 < v <= 1 for v in values.values()):
            raise ValueError("invalid_under_relaxation")
        return values


class ReferenceValuesSpec(StrictModel):
    area_m2: PositiveFloat | None = None
    length_m: PositiveFloat | None = None
    velocity_m_s: PositiveFloat | None = None
    density_kg_m3: PositiveFloat | None = None
    temperature_k: PositiveFloat | None = None
    pressure_pa: float | None = None


class AcceptanceSpec(StrictModel):
    relative_tolerances: dict[Name, NonNegativeFloat] = {}
    energy_reference_w: PositiveFloat | None = None
    conservation_tolerances: dict[Name, NonNegativeFloat] = {}
    observation_tolerances: dict[Name, NonNegativeFloat] = {}


class FigureSpec(StrictModel):
    figure_id: Name | None = None
    job: dict | None = None
    backend: Literal["auto", "pyvista", "paraview"] | None = None
    backend_order: list[Literal["matplotlib", "pyvista", "paraview"]] | None = None
    macro: Name | None = None
    layout: Name | None = None
    panels: list[Name] = []
    colorbar_groups: dict[Name, list[Name]] = {}
    reference_overlays: list[Name] = []

    @model_validator(mode="after")
    def figure_mode(self) -> Self:
        if self.backend_order is not None:
            from .figure_intent import backend_policy
            backend_policy(self.model_dump(exclude_none=True))
        if self.job is not None:
            from .figure_intent import controlled_job
            if not self.figure_id or self.layout or self.panels or self.colorbar_groups or self.reference_overlays:
                raise ValueError("VIZ_AMBIGUOUS_SOURCE")
            controlled_job(self.job)
            if self.macro and self.job.get("vizspec", {}).get("macro") != self.macro:
                raise ValueError("VIZ_MACRO_ARGS")
            return self
        if self.macro and not (self.layout or self.panels):
            return self
        if not self.macro and self.layout and self.panels:
            return self
        raise ValueError("choose a macro or layout with panels")


class ResourceBudgetSpec(StrictModel):
    cores: PositiveInt
    memory_gb: PositiveFloat
    wall_time_s: PositiveFloat
    min_free_disk_gb: PositiveFloat | None = None


# Sub-schemas use the shared primitives above.
from .mesh_intent import MeshIntentSpec
from .observations import ObservationSpec
from .physics_modules import PhysicsModulesSpec
from .topology import TopologySpec


class CaseGraphSpec(StrictModel):
    schema_version: Literal[4]
    _version = field_validator("schema_version", mode="before")(_integer_literal)
    project_slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    title: Name
    source: SourceSpec
    materials: dict[Name, MaterialSpec] = Field(min_length=1)
    topology: TopologySpec
    mesh_intent: MeshIntentSpec | None = None
    physics: PhysicsModulesSpec
    named_expressions: dict[Identifier, NamedExpressionSpec] = {}
    boundaries: dict[Name, BoundarySpec]
    boundary_defaults: BoundaryDefaultsSpec | None = None
    sources: dict[Name, SourceTermSpec] = {}
    udf_extensions: list[UdfSourceSpec] = []
    native_settings_ops: list[NativeSettingOp] = []
    execution: ExecutionSpec | None = None
    reference_values: ReferenceValuesSpec | None = None
    observations: dict[Name, ObservationSpec] = {}
    acceptance: AcceptanceSpec
    figures: list[FigureSpec] = []
    characteristic_length: QuantitySpec
    resources: ResourceBudgetSpec
    confirmed: bool
    origin: Name

    @field_validator("figures")
    @classmethod
    def check_figure_ids(cls, figures):
        from .figure_intent import obligations
        obligations({"figures": [item.model_dump(exclude_none=True) for item in figures]})
        return figures

    @field_validator("characteristic_length")
    @classmethod
    def length(cls, quantity: QuantitySpec) -> QuantitySpec:
        quantity.length_m()
        return quantity

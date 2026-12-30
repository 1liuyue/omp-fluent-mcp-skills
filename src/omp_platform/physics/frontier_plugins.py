"""Offline Tier 1 semantic writes. No solver access or implicit capability discovery.

The context binds names to the enclosing case. A missing plugin is off, represented
by False at each of its logical paths. The snapshot uses the same flat paths as
the plan, with full nested values, including bindings. Rates and scalars are SI.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from enum import IntEnum
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter
from typing import Literal, Protocol

import numpy as np
from pydantic import Field, PositiveFloat, PositiveInt, field_validator

from omp_platform.ir.schema import Name, StrictModel, Vector
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


class Stage(IntEnum):
    MATERIAL = 1
    SOLVER = 2
    CONSTITUENTS = 3
    TURBULENCE = 4
    MOTION = 5
    PARTICLES_AND_REACTIONS = 6
    COUPLING = 7


class FrontierContext(StrictModel):
    materials: list[Name] = Field(min_length=1)
    solver: Literal["pressure-based", "density-based-implicit", "density-based-explicit"]
    time_mode: Literal["steady", "transient"]
    dimension: Literal[2, 3]
    thermal: bool
    regions: list[Name]
    boundaries: dict[Name, Name]


@dataclass(frozen=True)
class ConservationClause:
    kind: str
    members: tuple[str, ...] = ()
    pairs: tuple[tuple[str, str], ...] = ()
    two_way: bool = False
    evaporating: bool = False
    sites: tuple[str, ...] = ()


@dataclass(frozen=True)
class Write:
    stage: Stage
    path: str
    value: object


@dataclass(frozen=True)
class FrontierPlan:
    writes: tuple[Write, ...]
    _assertions: dict[str, object]
    conservation_clauses: tuple[ConservationClause, ...]

    @property
    def assertions(self) -> dict[str, object]:
        """Keep exported nested values independent of the cold-readback baseline."""
        return deepcopy(self._assertions)


class PhysicsModulePlugin(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def stage(self) -> Stage: ...

    @property
    def depends_on(self) -> tuple[str, ...]: ...

    @property
    def conflicts(self) -> tuple[str, ...]: ...

    @property
    def paths(self) -> tuple[str, ...]: ...

    def compile(self, settings: dict, context: FrontierContext,
                capabilities: frozenset[str]) -> tuple[list[Write], list[ConservationClause]]: ...


def _require(condition, code):
    if not condition:
        raise ValueError(code)


def _capability(available, name):
    _require(name in available, f"CAPABILITY_MISSING: {name}")


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _fractions(values, prefix):
    _require(isinstance(values, dict) and values and
             all(_finite(v) and 0 <= v <= 1 for v in values.values()), prefix + "_RANGE")
    _require(abs(math.fsum(values.values()) - 1) <= 1e-8, prefix + "_SUM")
    return values


class ModuleSettings(StrictModel):
    def validate_case(self, ctx, capabilities) -> list[ConservationClause]:
        raise NotImplementedError

    def split(self) -> tuple[dict, ...]:
        return (self.model_dump(exclude_none=True),)


@dataclass(frozen=True)
class SchemaPlugin:
    """One schema may emit several writes, e.g. species before reactions."""

    name: str
    schema: type[ModuleSettings]
    targets: tuple[tuple[Stage, str], ...]
    depends_on: tuple[str, ...] = ()
    conflicts: tuple[str, ...] = ()

    @property
    def paths(self):
        return tuple(path for _, path in self.targets)

    @property
    def stage(self):
        return self.targets[0][0]

    def compile(self, settings, context, capabilities):
        module = self.schema.model_validate(settings)
        clauses = module.validate_case(context, capabilities)
        return [Write(stage, path, value) for (stage, path), value in
                zip(self.targets, module.split(), strict=True)], clauses


class Interaction(StrictModel):
    kind: Literal["csf", "drag", "lee", "cavitation"]
    primary: Name
    secondary: Name
    model: Literal["constant", "schiller-naumann"] | None = None
    coefficient: float | None = None
    parameters: dict[Name, PositiveFloat] | None = None


class Multiphase(ModuleSettings):
    model: Literal["vof", "mixture", "eulerian"]
    fractions: dict[Name, float]
    interactions: list[Interaction] = []

    @field_validator("fractions", mode="before")
    @classmethod
    def fractions_closed(cls, values):
        return _fractions(values, "PHASE_FRACTION")

    def validate_case(self, ctx, capabilities):
        _capability(capabilities, self.model)
        _require(len(self.fractions) >= 2 and set(self.fractions) <= set(ctx.materials),
                 "INVALID_PHASE_MATERIALS")
        transfers = []
        seen = set()
        for item in self.interactions:
            a, b = item.primary, item.secondary
            _require(a != b and {a, b} <= self.fractions.keys(), "INVALID_PHASE_PAIR")
            key = (item.kind if item.kind in ("csf", "drag") else "transfer", frozenset((a, b)))
            _require(key not in seen, "MODEL_CONFLICT")
            seen.add(key)
            _capability(capabilities, item.kind)
            if item.kind == "csf":
                _require(self.model == "vof" and not item.model and item.parameters is None, "MODEL_CONFLICT")
                _require(item.coefficient is not None and item.coefficient > 0, "SURFACE_TENSION_REQUIRED")
            elif item.kind == "drag":
                _require(self.model != "vof" and item.parameters is None, "MODEL_CONFLICT")
                if item.model == "schiller-naumann":
                    _require(item.coefficient is None, "MODEL_CONFLICT")
                else:
                    _require(item.model == "constant" and item.coefficient is not None
                             and item.coefficient > 0, "DRAG_PARAMETER_REQUIRED")
                _capability(capabilities, item.model)
            else:
                _require(item.model is None and item.coefficient is None, "MODEL_CONFLICT")
                _require(item.kind != "lee" or ctx.thermal, "LEE_REQUIRES_THERMAL")
                _require(item.parameters, "TRANSFER_PARAMETER_REQUIRED")
                transfers.append((a, b))
        clauses = [ConservationClause("phase_mass", tuple(self.fractions), tuple(transfers))]
        if transfers:
            clauses.append(ConservationClause("interphase_transfer", pairs=tuple(transfers)))
        return clauses


class Injection(StrictModel):
    material: Name
    boundary: Name
    diameter_m: float
    mass_flow_kg_s: float
    velocity_m_s: Vector
    evaporating: bool

    @field_validator("diameter_m", "mass_flow_kg_s", mode="before")
    @classmethod
    def positive(cls, value, info):
        code = "DPM_INVALID_DIAMETER" if info.field_name == "diameter_m" else "DPM_INVALID_FLOW_RATE"
        _require(_finite(value) and value > 0, code)
        return value


class Dpm(ModuleSettings):
    coupling: Literal["one-way", "two-way"]
    injections: list[Injection] = Field(min_length=1)

    def validate_case(self, ctx, capabilities):
        _capability(capabilities, self.coupling)
        for injection in self.injections:
            _require(injection.material in ctx.materials and injection.boundary in ctx.boundaries,
                     "UNBOUND_INJECTION")
        return [ConservationClause("dpm_exchange", two_way=self.coupling == "two-way",
                                   evaporating=any(i.evaporating for i in self.injections))]

    def split(self):
        return self.model_dump(exclude={"coupling"}), {"coupling": self.coupling}


class Turbulence(ModuleSettings):
    model: Literal["les-smagorinsky", "les-wale", "les-wmles", "des", "sbes", "rsm", "transition-sst"]
    wall_treatment: Literal["wall-resolved", "wall-function"]
    y_plus: PositiveFloat

    def validate_case(self, ctx, capabilities):
        _capability(capabilities, self.model)
        if self.model.startswith("les-") or self.model in ("des", "sbes"):
            _require(ctx.time_mode == "transient", "UNSTEADY_MODEL_REQUIRED")
            _require(ctx.dimension == 3, "THREE_DIMENSIONS_REQUIRED")
        # Conservative screening bands for a representative near-wall y+.
        resolved = self.wall_treatment == "wall-resolved"
        compatible = (self.y_plus <= 2 and self.model != "les-wmles" if resolved else
                      30 <= self.y_plus <= 300 and self.model != "transition-sst")
        _require(compatible, "WALL_MESH_INCOMPATIBLE")
        return []


class Motion(ModuleSettings):
    model: Literal["sliding", "dynamic", "6dof"]
    region: Name
    interface: Name | None = None
    mass: float | None = None
    inertia: list[list[float]] | None = None

    @field_validator("mass", "inertia", mode="wrap")
    @classmethod
    def rigid_numbers(cls, value, handler):
        try:
            return handler(value)
        except ValueError as exc:
            raise ValueError("INVALID_RIGID_BODY_PROPERTIES") from exc

    def validate_case(self, ctx, capabilities):
        _capability(capabilities, self.model)
        _require(ctx.time_mode == "transient", "SLIDING_REQUIRES_TRANSIENT" if self.model == "sliding"
                 else "DYNAMIC_REQUIRES_TRANSIENT")
        _require(self.region in ctx.regions, "UNBOUND_MOTION")
        if self.model == "sliding":
            _require(ctx.boundaries.get(self.interface) == "interface", "UNBOUND_INTERFACE")
        else:
            _require(self.interface is None, "MODEL_CONFLICT")
        if self.model == "6dof":
            code = "INVALID_RIGID_BODY_PROPERTIES"
            _require(self.mass is not None and self.mass > 0 and self.inertia is not None
                     and len(self.inertia) == 3 and all(len(row) == 3 for row in self.inertia), code)
            tensor = np.asarray(self.inertia)
            _require(np.array_equal(tensor, tensor.T), code)
            try:
                eigenvalues = np.linalg.eigvalsh(tensor)
            except np.linalg.LinAlgError as exc:
                raise ValueError(code) from exc
            _require(np.all(np.isfinite(eigenvalues) & (eigenvalues > 0)), code)
        else:
            _require(self.mass is None and self.inertia is None, "MODEL_CONFLICT")
        return [ConservationClause("ale_storage"), ConservationClause("geometric_conservation")]



class NonNewtonian(ModuleSettings):
    material: Name
    model: Literal["power-law", "carreau", "herschel-bulkley"]
    parameters: dict[Name, PositiveFloat]
    shear_rate_range: list[PositiveFloat]
    viscosity_bounds: list[PositiveFloat]

    def validate_case(self, ctx, capabilities):
        _capability(capabilities, self.model)
        _require(self.material in ctx.materials, "UNBOUND_MATERIAL")
        required = {
            "power-law": {"consistency", "index"},
            "carreau": {"mu_zero", "mu_inf", "time_constant", "index"},
            "herschel-bulkley": {"consistency", "index", "yield_stress"},
        }
        _require(self.parameters.keys() == required[self.model], "CONSTITUTIVE_PARAMETERS_REQUIRED")
        for bounds in (self.shear_rate_range, self.viscosity_bounds):
            _require(len(bounds) == 2 and bounds[0] < bounds[1], "INVALID_RHEOLOGY_RANGE")
        if self.model == "carreau":
            lo, hi = self.viscosity_bounds
            _require(lo <= self.parameters["mu_inf"] < self.parameters["mu_zero"] <= hi,
                     "INVALID_VISCOSITY_BOUNDS")
        return []


class Composition(ModuleSettings):
    fractions: dict[Name, float]

    @field_validator("fractions", mode="before")
    @classmethod
    def fractions_closed(cls, values):
        return _fractions(values, "SPECIES_FRACTION")


class RealGas(Composition):
    material: Name
    eos: Literal["peng-robinson", "soave-redlich-kwong", "redlich-kwong"]
    pressure_range_pa: list[PositiveFloat]
    temperature_range_k: list[PositiveFloat]
    pressure_pa: PositiveFloat
    temperature_k: PositiveFloat

    def validate_case(self, ctx, capabilities):
        _capability(capabilities, self.eos)
        _require(self.material in ctx.materials, "UNBOUND_MATERIAL")
        _require(ctx.thermal, "REAL_GAS_REQUIRES_THERMAL")
        for value, bounds in ((self.pressure_pa, self.pressure_range_pa),
                              (self.temperature_k, self.temperature_range_k)):
            _require(len(bounds) == 2 and bounds[0] < bounds[1] and bounds[0] <= value <= bounds[1],
                     "EOS_OUT_OF_DOMAIN")
        return []


class Surface(StrictModel):
    wall: Name
    site_density: PositiveFloat
    coverages: dict[Name, float]
    reactions: list[dict[Name, float]] = Field(min_length=1)

    @field_validator("coverages", mode="before")
    @classmethod
    def sites_closed(cls, values):
        return _fractions(values, "SURFACE_COVERAGE")


class Chemkin(Composition):
    """Signed net stoichiometric columns, negative for reactants."""

    atoms: dict[Name, dict[Name, PositiveInt]]
    reactions: list[dict[Name, float]]
    surface_reactions: Surface | None = None

    def validate_case(self, ctx, capabilities):
        surface = self.surface_reactions
        species = set(self.fractions)
        reactions = list(self.reactions)
        if surface:
            _capability(capabilities, "surface_reactions")
            _require(ctx.boundaries.get(surface.wall) == "wall", "SURFACE_WALL_REQUIRED")
            _require(species.isdisjoint(surface.coverages), "MODEL_CONFLICT")
            species.update(surface.coverages)
            reactions.extend(surface.reactions)
        _require(reactions and self.atoms.keys() == species and
                 all(self.atoms[name] for name in self.fractions), "INVALID_ELEMENT_MATRIX")
        elements = tuple(sorted({e for row in self.atoms.values() for e in row}))
        for index, column in enumerate(reactions):
            allowed = self.fractions.keys() if index < len(self.reactions) else species
            _require(column.keys() <= allowed and column and min(column.values()) < 0 < max(column.values())
                     and all(column.values()), "INVALID_REACTION")
            # Sparse atom matrix. Decimal stoichiometry is compared exactly.
            for element in elements:
                total = sum(Fraction(str(nu)) * self.atoms[name][element]
                            for name, nu in column.items() if element in self.atoms[name])
                _require(total == 0, "REACTION_ELEMENT_IMBALANCE")
        clauses = [ConservationClause("element_balance", elements)]
        if surface:
            clauses.append(ConservationClause("surface_site_balance", elements, sites=tuple(surface.coverages)))
        return clauses

    def split(self):
        return (self.model_dump(include={"fractions", "atoms"}), {"reactions": self.reactions},
                self.surface_reactions.model_dump() if self.surface_reactions else False)


class FrontierPhysicsRegistry:
    """Explicit registry. Each standard() call creates an independent instance."""

    def __init__(self, plugins: Iterable[PhysicsModulePlugin] = ()):
        self.plugins: dict[str, PhysicsModulePlugin] = {}
        for plugin in plugins:
            self.register(plugin)

    def register(self, plugin: PhysicsModulePlugin):
        _require(plugin.name not in self.plugins and plugin.paths, "DUPLICATE_OR_EMPTY_PLUGIN")
        self.plugins[plugin.name] = plugin

    @classmethod
    def standard(cls):
        return cls([
            SchemaPlugin("non-newtonian", NonNewtonian, ((Stage.MATERIAL, "materials.viscosity"),)),
            SchemaPlugin("real-gas", RealGas, ((Stage.MATERIAL, "materials.eos"),)),
            SchemaPlugin("multiphase", Multiphase, ((Stage.CONSTITUENTS, "models.multiphase"),)),
            SchemaPlugin("chemkin", Chemkin, (
                (Stage.CONSTITUENTS, "models.species"),
                (Stage.PARTICLES_AND_REACTIONS, "models.chemkin"),
                (Stage.COUPLING, "models.surface_reactions"))),
            SchemaPlugin("turbulence", Turbulence, ((Stage.TURBULENCE, "models.turbulence"),)),
            SchemaPlugin("motion", Motion, ((Stage.MOTION, "models.motion"),)),
            SchemaPlugin("dpm", Dpm, (
                (Stage.PARTICLES_AND_REACTIONS, "models.dpm"),
                (Stage.COUPLING, "coupling.dpm"))),
        ])

    def ordered(self, active: set[str]):
        _require(active <= self.plugins.keys(), "UNKNOWN_MODULE")
        graph = TopologicalSorter()
        for name in sorted(active):
            plugin = self.plugins[name]
            _require(set(plugin.depends_on) <= active, "DEPENDENCY_MISSING")
            _require(active.isdisjoint(plugin.conflicts), "MODEL_CONFLICT")
            earlier = sorted(n for n in active if self.plugins[n].stage < plugin.stage)
            graph.add(name, *plugin.depends_on, *earlier)
        try:
            return tuple(self.plugins[name] for name in graph.static_order())
        except CycleError as exc:
            raise ValueError("DEPENDENCY_CYCLE") from exc


def compile_frontier_physics(context: dict, modules: dict[str, dict], *,
                             capabilities: Iterable[str],
                             registry: FrontierPhysicsRegistry | None = None) -> FrontierPlan:
    """Compile logical paths only. Capabilities include active plugin and selected model names."""
    ctx = FrontierContext.model_validate(context)
    registry = registry if registry is not None else FrontierPhysicsRegistry.standard()
    available = frozenset(capabilities)
    _require(len(set(ctx.materials)) == len(ctx.materials) and len(set(ctx.regions)) == len(ctx.regions),
             "DUPLICATE_BINDING")
    writes = [Write(Stage.MATERIAL, "materials.names", ctx.materials),
              Write(Stage.SOLVER, "flow", ctx.model_dump(exclude={"materials"}))]
    assertions: dict[str, object] = {op.path: False for op in writes}
    for plugin in registry.plugins.values():
        for path in plugin.paths:
            _require(path and not any(path == p or path.startswith(p + ".") or p.startswith(path + ".")
                                      for p in assertions), f"PATH_CONFLICT: {path}")
            assertions[path] = False

    clauses = []
    for plugin in registry.ordered(set(modules)):
        _capability(available, plugin.name)
        ops, obligations = plugin.compile(deepcopy(modules[plugin.name]), ctx, available)
        _require(tuple(op.path for op in ops) == plugin.paths and ops[0].stage == plugin.stage
                 and all(op.stage >= plugin.stage for op in ops), "INVALID_PLUGIN_WRITES")
        writes.extend(ops)
        clauses.extend(obligations)
    _require(len({c.kind for c in clauses}) == len(clauses), "DUPLICATE_CLAUSE")
    writes.sort(key=lambda op: op.stage)
    assertions.update({op.path: deepcopy(op.value) for op in writes})
    return FrontierPlan(tuple(writes), assertions, tuple(clauses))


def verify_frontier_cold_reload(compiled_plan: FrontierPlan, observed_snapshot: Mapping) -> dict:
    """Compare a fresh adapter snapshot. Missing evidence and proven drift stay distinct."""
    missing, drift = [], []

    def compare(path, expected, actual):
        if actual is None or (type(actual) is float and not math.isfinite(actual)):
            missing.append(path)
        elif isinstance(expected, dict) and isinstance(actual, Mapping):
            for key, value in expected.items():
                compare(f"{path}.{key}" if path else key, value, actual.get(key))
            drift.extend(f"{path}.{key}" if path else str(key) for key in actual.keys() - expected.keys())
        elif isinstance(expected, list) and isinstance(actual, list):
            for i, value in enumerate(expected):
                compare(f"{path}[{i}]", value, actual[i] if i < len(actual) else None)
            if len(actual) > len(expected):
                drift.append(path)
        elif type(expected) is not type(actual) or actual != expected:
            drift.append(path)

    compare("", compiled_plan.assertions, observed_snapshot)
    verdict = Verdict.FAIL if drift else Verdict.UNKNOWN if missing else MECHANICAL_MAX_VERDICT
    return {"verdict": verdict, "drift": sorted(drift), "missing": sorted(missing)}

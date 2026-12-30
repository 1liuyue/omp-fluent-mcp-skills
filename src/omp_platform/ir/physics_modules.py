"""Physics declarations, compatibility rules and conservation obligations."""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import NonNegativeFloat, PositiveFloat

from .schema import FileRef, Name, StrictModel, Vector

if TYPE_CHECKING:
    from .schema import CaseGraphSpec


class FlowSpec(StrictModel):
    solver: Literal["pressure-based", "density-based-implicit", "density-based-explicit", "none"]
    time_mode: Literal["steady", "transient"]
    compressible: bool
    operating_pressure_pa: NonNegativeFloat
    gravity_m_s2: Vector | None = None


class ThermalSpec(StrictModel):
    enabled: bool
    viscous_heating: bool = False


class PhaseInteraction(StrictModel):
    kind: Literal["csf", "drag", "lift", "lee", "cavitation"]
    primary: Name
    secondary: Name
    parameters: dict[Name, float] = {}


class VofLayer(StrictModel):
    """Patch the secondary phase below a plane in SI coordinates."""
    axis: Literal["x", "y", "z"]
    level_m: float


class MultiphaseSpec(StrictModel):
    model: Literal["off", "vof", "mixture", "eulerian"] = "off"
    phases: list[Name] = []
    interactions: list[PhaseInteraction] = []
    layer: VofLayer | None = None


class SpeciesSpec(StrictModel):
    components: list[Name] = []
    element_mass_fractions: dict[Name, dict[Name, PositiveFloat]] = {}
    enabled: bool = False
    reactions: Literal["off", "eddy-dissipation", "finite-rate-eddy-dissipation", "finite-rate", "edc"] = "off"
    chemkin_ref: FileRef | None = None
    surface_reactions: bool = False


class InjectionSpec(StrictModel):
    material: Name
    boundary: Name
    mass_flow_kg_s: PositiveFloat
    diameter_m: PositiveFloat
    velocity_m_s: Vector


class DpmSpec(StrictModel):
    enabled: bool = False
    coupling: Literal["one-way", "two-way"] = "one-way"
    injections: list[InjectionSpec] = []


class PhysicsModulesSpec(StrictModel):
    flow: FlowSpec
    thermal: ThermalSpec
    turbulence: Literal[
        "laminar", "spalart-allmaras", "k-epsilon-realizable", "sst-k-omega", "rsm",
        "transition-sst", "les-smagorinsky", "les-wale", "les-wmles", "des", "sbes",
    ] = "laminar"
    radiation: Literal["off", "p1", "do", "s2s"] = "off"
    multiphase: MultiphaseSpec = MultiphaseSpec()
    species: SpeciesSpec = SpeciesSpec()
    dpm: DpmSpec = DpmSpec()


@dataclass(frozen=True)
class PhysicsModule:
    name: str
    owned_paths: frozenset[str]
    check: Callable[[CaseGraphSpec], None]
    conservation: Callable[[CaseGraphSpec], Iterable[str]]


class PhysicsModuleRegistry:
    def __init__(self, modules: Iterable[PhysicsModule] = ()):
        self._modules: dict[str, PhysicsModule] = {}
        for module in modules:
            self.register(module)

    def register(self, module: PhysicsModule) -> None:
        if module.name in self._modules or not module.owned_paths:
            raise ValueError(f"duplicate or unowned physics module: {module.name}")
        self._modules[module.name] = module

    @property
    def owned_paths(self) -> frozenset[str]:
        return frozenset(path for mod in self._modules.values() for path in mod.owned_paths)

    def validate(self, spec: CaseGraphSpec) -> None:
        for mod in self._modules.values():
            mod.check(spec)
        for region in spec.topology.regions.values():
            if set(region.physics_scope or ()) - self._modules.keys():
                raise ValueError("unknown physics_scope")

    def clauses(self, spec: CaseGraphSpec) -> list[str]:
        return sorted({clause for mod in self._modules.values() for clause in mod.conservation(spec)})


def _flow(s: CaseGraphSpec) -> None:
    flow = s.physics.flow
    fluid = any(r.kind == "fluid" for r in s.topology.regions.values())
    if fluid != (flow.solver != "none") or (not fluid and flow.compressible):
        raise ValueError("flow solver incompatible with regions")
    if flow.solver in ("density-based-implicit", "density-based-explicit") and not flow.compressible:
        raise ValueError(f"{flow.solver} requires flow.compressible=True")
    if flow.compressible and not s.physics.thermal.enabled:
        raise ValueError("compressible flow requires thermal.enabled=True")
    for region in s.topology.regions.values():
        if region.porous and region.kind != "fluid":
            raise ValueError("porous region must be fluid")
        if region.motion and region.motion.kind != "mrf" and flow.time_mode != "transient":
            raise ValueError("moving mesh requires transient flow")
    for face in s.topology.interfaces.values():
        if face.kind == "sliding-mesh" and flow.time_mode != "transient":
            raise ValueError("sliding-mesh requires transient flow")
        if face.kind != "thermal-contact" and any(s.topology.regions[r].kind != "fluid" for r in face.regions):
            raise ValueError("flow interface requires fluid regions")


def _mass(s: CaseGraphSpec) -> Iterable[str]:
    if s.physics.flow.solver != "none":
        yield "mass"
        if s.physics.flow.time_mode == "transient":
            yield "mass-storage"
        if any(r.motion and r.motion.kind in ("dynamic", "sliding") for r in s.topology.regions.values()):
            yield "ale-mass-storage"


def _thermal(s: CaseGraphSpec) -> None:
    thermal = s.physics.thermal
    if thermal.viscous_heating and (not thermal.enabled or s.physics.flow.solver == "none"):
        raise ValueError("viscous heating requires thermal flow")
    if not thermal.enabled and (
        any(r.kind == "solid" or (r.porous and r.porous.thermal_non_equilibrium)
            for r in s.topology.regions.values())
        or any(i.kind == "thermal-contact" for i in s.topology.interfaces.values())
        or any(t.kind == "energy" for t in s.sources.values())
    ):
        raise ValueError("thermal module required")


def _energy(s: CaseGraphSpec) -> Iterable[str]:
    if s.physics.thermal.enabled:
        yield "energy"
        if s.physics.flow.time_mode == "transient":
            yield "energy-storage"
        if any(r.motion and r.motion.kind in ("dynamic", "sliding") for r in s.topology.regions.values()):
            yield "ale-energy-storage"
        if any(i.kind == "thermal-contact" for i in s.topology.interfaces.values()):
            yield "interface-heat-balance"


def _turbulence(s: CaseGraphSpec) -> None:
    model = s.physics.turbulence
    if model != "laminar" and s.physics.flow.solver == "none":
        raise ValueError("turbulence requires flow")
    if (model.startswith("les-") or model in ("des", "sbes")) and (
        s.source.dimension != 3 or s.physics.flow.time_mode != "transient"
    ):
        raise ValueError("scale resolving turbulence requires transient 3D")


def _radiation(s: CaseGraphSpec) -> None:
    if s.physics.radiation != "off" and not s.physics.thermal.enabled:
        raise ValueError("radiation requires thermal module")


def _multiphase(s: CaseGraphSpec) -> None:
    mp = s.physics.multiphase
    if mp.layer and (mp.model != "vof" or len(mp.phases) != 2 or not math.isfinite(mp.layer.level_m)
                     or "xyz".index(mp.layer.axis) >= s.source.dimension):
        raise ValueError("invalid_vof_layer")
    if mp.model == "off":
        if mp.phases or mp.interactions:
            raise ValueError("disabled multiphase has phase settings")
        return
    if s.physics.flow.solver == "none" or len(mp.phases) < 2 or len(set(mp.phases)) != len(mp.phases):
        raise ValueError("multiphase requires flow and distinct phases")
    for phase in mp.phases:
        if phase not in s.materials or s.materials[phase].kind not in ("fluid", "mixture"):
            raise ValueError(f"invalid phase material: {phase}")
    for pair in mp.interactions:
        if pair.primary == pair.secondary or {pair.primary, pair.secondary}.difference(mp.phases):
            raise ValueError("invalid phase interaction")
        if pair.kind == "lee" and not s.physics.thermal.enabled:
            raise ValueError("Lee model requires thermal module")


def _phases(s: CaseGraphSpec) -> Iterable[str]:
    for phase in s.physics.multiphase.phases:
        yield f"phase-mass:{phase}"
    if any(i.kind in ("lee", "cavitation") for i in s.physics.multiphase.interactions):
        yield "interphase-mass-transfer"


def _species(s: CaseGraphSpec) -> None:
    sp = s.physics.species
    if sp.components and (not sp.enabled or len(set(sp.components)) != len(sp.components)):
        raise ValueError("invalid species components")
    if sp.element_mass_fractions and (sp.element_mass_fractions.keys() != set(sp.components)
            or any(not math.isclose(math.fsum(row.values()), 1.) for row in sp.element_mass_fractions.values())):
        raise ValueError("invalid element fractions")
    if sp.enabled and s.physics.flow.solver == "none":
        raise ValueError("species requires flow")
    if not sp.enabled and (sp.reactions != "off" or sp.surface_reactions or sp.chemkin_ref
                           or any(t.kind == "species" for t in s.sources.values())):
        raise ValueError("species module required")


def _atoms(s: CaseGraphSpec) -> Iterable[str]:
    sp = s.physics.species
    if sp.enabled:
        yield "element-balance" if sp.reactions != "off" or sp.surface_reactions else "species-mass"


def _dpm(s: CaseGraphSpec) -> None:
    dpm = s.physics.dpm
    if not dpm.enabled and (dpm.injections or dpm.coupling != "one-way"):
        raise ValueError("disabled DPM has injection or coupling settings")
    if dpm.enabled and (s.physics.flow.solver == "none" or not dpm.injections):
        raise ValueError("DPM requires flow and injections")
    for injection in dpm.injections:
        if injection.material not in s.materials or injection.boundary not in s.boundaries:
            raise ValueError("unbound DPM injection")


PHYSICS_REGISTRY = PhysicsModuleRegistry([
    PhysicsModule("flow", frozenset({"setup.general.solver", "setup.general.operating_conditions",
                                     "setup.operating_conditions", "setup.models.flow"}), _flow, _mass),
    PhysicsModule("thermal", frozenset({"setup.models.energy"}), _thermal, _energy),
    PhysicsModule("turbulence", frozenset({"setup.models.viscous", "setup.models.turbulence"}),
                  _turbulence, lambda s: ()),
    PhysicsModule("radiation", frozenset({"setup.models.radiation"}), _radiation,
                  lambda s: ("radiative-heat-balance",) if s.physics.radiation != "off" else ()),
    PhysicsModule("multiphase", frozenset({"setup.models.multiphase"}), _multiphase, _phases),
    PhysicsModule("species", frozenset({"setup.models.species"}), _species, _atoms),
    PhysicsModule("dpm", frozenset({"setup.models.dpm", "setup.models.discrete_phase"}), _dpm,
                  lambda s: ("particle-mass",) if s.physics.dpm.enabled else ()),
])

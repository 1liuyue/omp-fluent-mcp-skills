"""Cross-field checks and deterministic resolution against an optional zone inventory."""
from __future__ import annotations

from dataclasses import dataclass
from fnmatch import fnmatchcase
from graphlib import TopologicalSorter
from typing import Iterable

from .observations import RoleTarget
from .physics_modules import PHYSICS_REGISTRY
from .schema import (
    BoundarySpec, BoussinesqLaw, CaseGraphSpec, NamedExpressionRef, PiecewiseLinearLaw,
    QuantitySpec, SinusoidalLawSpec, UdfRef,
)
from .tier2_guard import guard_tier2_path
from .topology import periodic_shadow_name


@dataclass(frozen=True)
class PrecheckResult:
    expanded_boundaries: dict[str, BoundarySpec]
    resolved_entity_groups: dict[str, list[str]]
    periodic_shadows: dict[str, str]
    observation_order: list[str]


def _regions(spec: CaseGraphSpec) -> None:
    regions = spec.topology.regions
    for name, region in regions.items():
        material = spec.materials.get(region.material)
        if not material or material.kind not in (("fluid", "mixture") if region.kind == "fluid" else ("solid",)):
            raise ValueError(f"missing or incompatible material: {name}.{region.material}")
    for name, face in spec.topology.interfaces.items():
        if set(face.regions) - regions.keys():
            raise ValueError(f"unknown interface region: {name}")
    for name, term in spec.sources.items():
        if term.region not in regions or (regions[term.region].kind == "solid" and term.kind != "energy"):
            raise ValueError(f"invalid source region: {name}")
        if (term.kind == "species") != (term.species is not None):
            raise ValueError(f"invalid species source: {name}")


def _resolve(spec: CaseGraphSpec, discovered: dict[str, str] | None,
             connectivity: dict[str, list[str]] | None):
    # Inventory labels are evidence. Never normalize a mesh name or silently
    # collapse two different names during default expansion.
    if discovered is not None and (
        not isinstance(discovered, dict)
        or any(not isinstance(v, str) or not v or v != v.strip() for pair in discovered.items() for v in pair)
    ):
        raise ValueError("invalid discovered_zones")
    top = spec.topology
    boundaries = dict(spec.boundaries)
    types: dict[str, str] = {}
    owners: dict[str, set[str]] = {}
    shadows = {}

    def bind(zone: str, kind: str, regions: Iterable[str], allowed: tuple[str, ...] = ()):
        if zone in types:
            raise ValueError(f"duplicate zone binding: {zone}")
        actual = discovered.get(zone) if discovered is not None else None
        if discovered is not None and actual is None and kind not in ("solid", "fluid"):
            raise ValueError(f"missing discovered zone: {zone}")
        if actual is not None and actual not in (kind, *allowed):
            raise ValueError(f"zoneType mismatch: {zone} ({actual} vs {kind})")
        types[zone] = actual or kind
        owners[zone] = set(regions)

    for role, region in top.regions.items():
        bind(region.zone, region.kind, [role])
    region_roles = {region.zone: role for role, region in top.regions.items()}
    for interface in top.interfaces.values():
        for zone in interface.zones:
            allowed = ("wall", "wall-shadow") if interface.kind == "thermal-contact" else ("interior",)
            bind(zone, "interface", interface.regions, allowed)
    for role, pair in top.periodic_pairs.items():
        shadow = pair.shadow_zone
        canonical = periodic_shadow_name(pair.zone)
        if discovered is not None and shadow not in discovered and canonical in discovered:
            shadow = canonical
        shadows[role] = shadow
        bind(pair.zone, "periodic", [])
        bind(shadow, "periodic-shadow", [], ("periodic",))

    def boundary(bc: BoundarySpec) -> BoundarySpec:
        if bc.region and bc.region not in top.regions:
            raise ValueError(f"unknown boundary region: {bc.region}")
        if bc.kind == "axis" and spec.source.two_dim_space != "axisymmetric":
            raise ValueError("axis requires axisymmetric source")
        flow = bc.kind not in ("wall", "symmetry", "axis")
        if flow and (spec.physics.flow.solver == "none" or (bc.region and top.regions[bc.region].kind == "solid")):
            raise ValueError(f"flow boundary on solid: {bc.zone}")
        # None denotes a legacy inventory-only caller. An empty discovery is
        # evidence of missing adjacency, never permission to guess an owner.
        if connectivity is not None and bc.kind not in ("fan", "porous-jump"):
            adjacent = connectivity.get(bc.zone)
            if adjacent is None and len(top.regions) == 1:
                owner = next(iter(top.regions))
            elif not isinstance(adjacent, list) or len(adjacent) != 1 or not isinstance(adjacent[0], str):
                raise ValueError(f"missing or ambiguous connectivity: {bc.zone} ({adjacent})")
            else:
                cell = adjacent[0]
                owner = region_roles.get(cell)
                if owner is None or (discovered is not None and discovered.get(cell) not in ("fluid", "solid")):
                    raise ValueError(f"unknown adjacent cell zone: {bc.zone} ({cell})")
            if bc.region and bc.region != owner:
                raise ValueError(f"boundary region mismatch: {bc.zone} ({bc.region} vs {owner})")
            if flow and top.regions[owner].kind == "solid":
                raise ValueError(f"flow boundary on solid: {bc.zone}")
            if not bc.region and adjacent is not None:
                bc = bc.model_copy(update={"region": owner})
        bind(bc.zone, bc.kind, [bc.region] if bc.region else top.regions if len(top.regions) == 1 else [])
        return bc

    for role, bc in spec.boundaries.items():
        if role.startswith("@default:"):
            raise ValueError("reserved boundary role")
        boundaries[role] = boundary(bc)
    defaults = spec.boundary_defaults
    if defaults and not discovered:
        raise ValueError("boundary_defaults requires discovered_zones")
    if defaults:
        for template in (defaults.wall, defaults.symmetry):
            if template and template.region and template.region not in top.regions:
                raise ValueError(f"unknown default boundary region: {template.region}")
    for zone, kind in sorted((discovered or {}).items()):
        if zone in types or kind == "interior":
            continue
        template = getattr(defaults, kind) if defaults and kind in ("wall", "symmetry") else None
        if not template:
            raise ValueError(f"uncovered_zone: {zone} ({kind})")
        bc = BoundarySpec(zone=zone, **template.model_dump())
        boundaries[f"@default:{zone}"] = boundary(bc)

    groups = {}
    for role, selector in top.entity_groups.items():
        if selector.region and selector.region not in top.regions:
            raise ValueError(f"unknown selector region: {role}")
        if selector.zones is not None:
            selected = set(selector.zones)
            if selected - types.keys() or any(
                selector.zone_type and types[z] != selector.zone_type for z in selected
            ):
                raise ValueError(f"unknown or mismatched group zone: {role}")
        else:
            selected = {
                zone for zone, kind in types.items()
                if (not selector.zone_type or selector.zone_type == kind)
                and (not selector.pattern or fnmatchcase(zone, selector.pattern))
                and (not selector.region or selector.region in owners[zone])
            }
            if selector.region and any(
                kind == selector.zone_type and not owners[zone] for zone, kind in types.items()
            ):
                raise ValueError(f"ambiguous zone ownership: {role}")
        if not selected:
            raise ValueError(f"empty entity group: {role}")
        groups[role] = sorted(selected)
    return boundaries, groups, shadows


def _temperature(value) -> tuple[float, float]:
    if isinstance(value, float):
        return value, value
    if isinstance(value, QuantitySpec):
        if value.unit not in ("K", "degC", "C"):
            raise ValueError("unknown boundary temperature unit")
        kelvin = value.value if value.unit == "K" else value.value + 273.15
        return kelvin, kelvin
    if isinstance(value, SinusoidalLawSpec):
        return value.offset - abs(value.amplitude), value.offset + abs(value.amplitude)
    raise ValueError("cannot bound boundary temperature for piecewise-linear table")


def _laws(spec: CaseGraphSpec, boundaries: dict[str, BoundarySpec]) -> None:
    hooks = {}
    files = set()
    for source in spec.udf_extensions:
        if source.rel_path in files or hooks.keys() & source.hooks.keys():
            raise ValueError("duplicate UDF source or hook")
        files.add(source.rel_path)
        hooks.update(source.hooks)

    def reference(value, macro: str):
        if isinstance(value, list):
            for component in value:
                reference(component, macro)
        elif isinstance(value, UdfRef) and hooks.get(value.hook) != macro:
            raise ValueError(f"undeclared {macro} hook: {value.hook}")
        elif isinstance(value, NamedExpressionRef) and value.name not in spec.named_expressions:
            raise ValueError(f"unknown named expression: {value.name}")

    for region in spec.topology.regions.values():
        if porous := region.porous:
            for items in (porous.viscous_resistance_m2, porous.inertial_resistance_m):
                if spec.source.dimension == 3 and len(items) != 3:
                    raise ValueError("expected_3d_resistance")
                if spec.source.dimension == 2 and len(items) == 3 and items[2] != 0:
                    raise ValueError("nonzero_2d_z_resistance")
                reference(items, "DEFINE_PROFILE")
    for term in spec.sources.values():
        reference(term.value, "DEFINE_SOURCE")
    temperatures = []
    templates = spec.boundary_defaults
    for bc in [*boundaries.values(), *([templates.wall, templates.symmetry] if templates else [])]:
        if bc is None:
            continue
        for key, value in bc.values.items():
            reference(value, "DEFINE_PROFILE")
            if "temperature" in key.lower() or key.lower() in ("t", "t_k", "temp", "temp_k"):
                temperatures.append(value)
    for material in spec.materials.values():
        for law in material.properties.values():
            reference(law, "DEFINE_PROPERTY")
            if isinstance(law, BoussinesqLaw) and (
                not spec.physics.thermal.enabled or not any(spec.physics.flow.gravity_m_s2 or [])
            ):
                raise ValueError("boussinesq requires thermal module and nonzero gravity")
            if isinstance(law, PiecewiseLinearLaw):
                for value in temperatures:
                    low, high = _temperature(value)
                    if not law.points[0].temperature_k <= low <= high <= law.points[-1].temperature_k:
                        raise ValueError("boundary temperature outside piecewise-linear table")


def _observations(spec: CaseGraphSpec, boundaries: dict[str, BoundarySpec]) -> list[str]:
    targets = {
        "region": spec.topology.regions, "interface": spec.topology.interfaces,
        "entity_group": spec.topology.entity_groups, "boundary": boundaries,
    }
    if spec.acceptance.observation_tolerances.keys() - spec.observations.keys():
        raise ValueError("unknown acceptance observation")
    graph = TopologicalSorter()
    for name, op in sorted(spec.observations.items()):
        for target in (op.target, op.reference_target):
            if isinstance(target, RoleTarget) and target.role not in targets[target.kind]:
                raise ValueError(f"unknown observation target: {target.role}")
        if name in op.depends_on:
            raise ValueError(f"self observation dependency: {name}")
        if set(op.depends_on) - spec.observations.keys():
            raise ValueError(f"missing observation dependency: {name}")
        if op.temporal and spec.physics.flow.time_mode != "transient":
            raise ValueError("temporal observation requires transient flow")
        graph.add(name, *sorted(op.depends_on))
    return list(graph.static_order())


def _relaxation(spec: CaseGraphSpec) -> None:
    values = spec.execution and spec.execution.under_relaxation
    if not values:
        return
    physics = spec.physics
    if physics.flow.solver.startswith("density-based"):
        raise ValueError("under_relaxation_requires_pressure_based")
    turbulence = {"k", "omega", "epsilon", "turb_viscosity"}
    if "temperature" in values and not physics.thermal.enabled:
        raise ValueError("temperature_relaxation_requires_thermal")
    if values.keys() & turbulence and physics.turbulence == "laminar":
        raise ValueError("turbulence_relaxation_requires_turbulence")
    allowed = turbulence | {"pressure", "momentum", "temperature", "density", "body_force"}
    if physics.multiphase.model == "vof":
        allowed.add("vof")
    if physics.radiation in ("p1", "do"):
        allowed.add("radiation")
    if physics.species.enabled:
        allowed.add("species")
        allowed.update("species_" + name for name in physics.species.components[:-1])
    if values.keys() - allowed:
        raise ValueError("invalid_under_relaxation")


def precheck_case_graph(spec: CaseGraphSpec, *, discovered_zones: dict[str, str] | None = None,
                        connectivity: dict[str, list[str]] | None = None) -> PrecheckResult:
    for op in spec.native_settings_ops:
        guard_tier2_path(op.path)
    if spec.mesh_intent:
        recipe = spec.mesh_intent.recipe
        if recipe:
            external = recipe.method == "external-mesh-import"
            target = {"external-mesh-import": "external-import", "gmsh-hxt-bl-poly": "gmsh",
                      "fluent-watertight-polyhexcore": ("fluent-ftm" if recipe.workflow_type == "Fault-tolerant Meshing"
                                                       else "fluent-watertight")}[recipe.method]
            if spec.mesh_intent.backend != target or spec.source.dimension != 3:
                raise ValueError("mesh recipe conflicts with backend or dimension")
            if spec.source.kind not in (("mesh", "case") if external else ("cad",)):
                raise ValueError("mesh recipe conflicts with source")
            if external and spec.source.cell_count and recipe.max_cells and spec.source.cell_count > recipe.max_cells:
                raise ValueError(f"source.cell_count={spec.source.cell_count} exceeds mesh.max_cells={recipe.max_cells}")
            if not external and not recipe.workflow_tasks:
                if not recipe.selectors or not recipe.remaining_wall:
                    raise ValueError("STEP mesh requires explicit selectors and wall")
                if set(recipe.selectors) | {recipe.remaining_wall} != set(spec.boundaries):
                    raise ValueError("missing STEP boundary roles")
                if spec.boundaries[recipe.remaining_wall].kind != "wall":
                    raise ValueError("expected STEP wall")
        for op in spec.mesh_intent.native_meshing_ops:
            guard_tier2_path(op.path)
    for bc in spec.boundaries.values():
        if bc.mass_fractions is not None and (not spec.physics.species.enabled
                or set(bc.mass_fractions) != set(spec.physics.species.components)):
            raise ValueError("species boundary mismatch")
    if spec.execution and spec.execution.steady_pressure:
        if (spec.physics.flow.time_mode != "transient" or spec.execution.stages[0].steps is not None
                or not all(stage.steps for stage in spec.execution.stages[1:]) or len(spec.execution.stages) < 2):
            raise ValueError("invalid steady initialization stage")
        for role, ref in spec.execution.steady_pressure.items():
            if (role not in spec.boundaries or spec.boundaries[role].kind != "pressure-outlet"
                    or ref.name not in spec.named_expressions):
                raise ValueError("invalid steady pressure")
    _relaxation(spec)
    _regions(spec)
    PHYSICS_REGISTRY.validate(spec)
    boundaries, groups, shadows = _resolve(spec, discovered_zones, connectivity)
    _laws(spec, boundaries)
    return PrecheckResult(boundaries, groups, shadows, _observations(spec, boundaries))

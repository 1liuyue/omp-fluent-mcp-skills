"""Versioned project normalization, shared quantities and v2 single-fluid runs."""
from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..convergence.criteria import equations, residual_plan, suggested_observables


class _Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False, str_strip_whitespace=True)


class Quantity(_Strict):
    value: float
    unit: str
    origin: str = Field(min_length=1)
    confirmed: bool

    def si(self, field: str, unit: str, alternate: str, factor: str) -> float:
        if not self.confirmed:
            raise ValueError(f'{field}: confirm the proposed value before freezing')
        if self.unit == unit:
            return self.value
        if self.unit != alternate:
            raise ValueError(f'{field}.unit: expected {unit} or {alternate}')
        result = float(Decimal(str(self.value)) * Decimal(factor))
        if not math.isfinite(result):
            raise ValueError(f'{field}: non-finite SI value')
        return result

    def length_m(self, field: str) -> float:
        result = self.si(field, 'm', 'mm', '0.001')
        if result <= 0:
            raise ValueError(f'{field} must be positive')
        return result


class Source(_Strict):
    kind: Literal['mesh', 'case', 'case_data', 'step']
    data_rel_path: str | None = Field(default=None, pattern=r'^inputs/[^/]+/[^/]+\.dat\.h5$')
    data_sha256: str | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    cell_count: int | None = Field(default=None, gt=0)
    rel_path: str = Field(pattern=r'^inputs/[^/]+/[^/]+$')
    sha256: str = Field(pattern='^[a-f0-9]{64}$')
    dimension: Literal[2, 3]
    coord_unit: Literal['m', 'mm']
    planar_depth: Quantity | None = None
    reference_depth: Quantity | None = None

    @model_validator(mode='after')
    def check_dimension(self) -> Self:
        if (self.dimension == 2) != (self.planar_depth is not None):
            raise ValueError('planar_depth required only for planar 2D')
        if self.reference_depth is not None and self.dimension != 2:
            raise ValueError('source.reference_depth applies only to planar 2D')
        suffix = {'step': ('.stp','.step'), 'mesh': ('.msh.h5','.msh')}.get(self.kind, '.cas.h5')
        if not self.rel_path.lower().endswith(suffix):
            raise ValueError('source.kind and registered file extension disagree')
        if self.kind == 'case_data':
            if self.data_rel_path != self.rel_path[:-7] + '.dat.h5' or not self.data_sha256:
                raise ValueError('case_data requires a co-located matching .dat.h5 and SHA-256')
        elif self.data_rel_path or self.data_sha256:
            raise ValueError('data reference requires case_data')
        return self

    def si(self) -> dict:
        source = self.model_dump(exclude={'planar_depth', 'reference_depth'})
        if self.planar_depth:
            depth = self.planar_depth.length_m('source.planar_depth')
            reference = self.reference_depth.length_m('source.reference_depth') if self.reference_depth else 1.
            scale = depth / reference
            if not 0 < scale < math.inf:
                raise ValueError('source: invalid planar integral scale')
            source.update(planar_depth_m=depth, reference_depth_m=reference, integral_scale=scale)
        return source


class Physics(_Strict):
    time_mode: Literal['steady']
    solver: Literal['pressure-based']
    turbulence: Literal['laminar', 'sst-k-omega', 'k-epsilon-realizable']
    turbulent_schmidt: float | None = Field(default=None, gt=0)
    enhanced_wall: Literal[True] | None = None
    energy: bool
    operating_pressure_pa: float | None = Field(default=None, gt=0)


class Material(_Strict):
    name: str = Field(min_length=1)
    density_kg_m3: float = Field(gt=0)
    viscosity_pa_s: float = Field(gt=0)
    specific_heat_j_kg_k: float | None = Field(default=None, gt=0)
    thermal_conductivity_w_m_k: float | None = Field(default=None, gt=0)


class Mixture(_Strict):
    name: str = Field(min_length=1)
    species: list[str] = Field(min_length=2)
    density_law: Literal['volume-weighted-mixing-law']
    viscosity_pa_s: float = Field(gt=0)
    diffusivity_m2_s: float = Field(gt=0)


class Observable(_Strict):
    role: str = Field(min_length=1)
    reference_role: str | None = None
    field: Literal['temperature_k', 'heat_rate_w', 'mass_fraction', 'pressure_pa', 'speed_m_s']
    species: str | None = None
    absolute_tol: float = Field(gt=0)
    relative_tol: float = Field(ge=0)


class Monitor(_Strict):
    batch_iterations: int = Field(default=10, gt=0)
    window: int = Field(default=2, ge=2)
    min_span_iterations: int = Field(default=50, ge=1)
    consecutive: int = Field(default=3, ge=1)
    absolute_tol_kg_s: float = Field(default=1e-10, gt=0)
    relative_tol: float = Field(default=.001, gt=0)
    residual_limits: dict[str, float] = Field(default_factory=dict)
    max_sample_age_s: int = Field(default=60, gt=0)
    resample_attempts: int = Field(default=2, ge=0, le=5)
    segment_batches: int = Field(default=10, gt=0)
    stagnation_drop: float = Field(default=.02, ge=0., le=.1)
    observables: dict[str, Observable] = Field(default_factory=dict)
    recovery: list[dict[Literal['urf_momentum', 'urf_pressure'], float]] = Field(default_factory=list, max_length=3)

    @model_validator(mode='after')
    def check_policy(self) -> Self:
        if any(not key or value <= 0 for key, value in self.residual_limits.items()):
            raise ValueError('finite positive residual limits required')
        if self.recovery and self.segment_batches < self.window:
            raise ValueError('recovery trial must fit in one iteration segment')
        if any(len(step) != 1 or not 0 < next(iter(step.values())) <= 1 for step in self.recovery):
            raise ValueError('one bounded relaxation factor per recovery')
        return self


class Stage(_Strict):
    iterations: int = Field(gt=0)
    monitor: Monitor | None = Field(default_factory=Monitor)
    discretization: dict[str, Literal['first-order-upwind', 'second-order-upwind', 'second-order']] = Field(default_factory=dict)
    equations: dict[str, bool] = Field(default_factory=dict)


class Solution(_Strict):
    initialization: Literal['standard', 'hybrid', 'resume']
    stages: list[Stage] = Field(min_length=1)
    residual_criteria: dict[str, float] = Field(default_factory=dict)
    residual_scaling: Literal['global', 'local', 'unscaled'] = 'global'
    normalize_residuals: bool = False
    coupling: Literal['SIMPLE', 'SIMPLEC', 'Coupled'] | None = None
    initial_relaxation: dict[Literal['urf_pressure', 'urf_momentum'], float] | None = None

    @model_validator(mode='after')
    def check_initial_relaxation(self):
        changes = self.initial_relaxation
        if changes is not None and (self.coupling not in ('SIMPLE', 'SIMPLEC') or len(changes) != 1
                                    or not 0 < next(iter(changes.values())) <= 1):
            raise ValueError('one segregated-flow relaxation factor in (0,1] required')
        return self


class Boundary(_Strict):
    kind: Literal['velocity-inlet', 'mass-flow-inlet', 'pressure-outlet', 'wall', 'symmetry']
    zone: str = Field(min_length=1)
    zone_id: int | None = Field(default=None, gt=0)
    gauge_pressure: Quantity | None = None
    velocity_m_s: float | None = Field(default=None, gt=0)
    inlet_method: Literal['normal-velocity', 'normal-mass-flow-rate'] | None = None
    reference_frame: Literal['absolute'] | None = None
    mass_flow_kg_s: float | None = Field(default=None, gt=0)
    heat_flux_w_m2: float | None = None
    temperature_k: float | None = Field(default=None, gt=0)
    turbulence_intensity: float | None = Field(default=None, gt=0, le=1)
    viscosity_ratio: float | None = Field(default=None, gt=0)
    mass_fractions: dict[str, float] | None = None

    @model_validator(mode='after')
    def check_condition(self) -> Self:
        method = {'velocity-inlet': 'normal-velocity', 'mass-flow-inlet': 'normal-mass-flow-rate'}.get(self.kind)
        if self.inlet_method is not None and self.inlet_method != method:
            raise ValueError('inlet_method does not match boundary kind')
        if method:
            self.inlet_method = method
            self.reference_frame = 'absolute'
        elif self.reference_frame is not None:
            raise ValueError('reference_frame is only supported for inlets')
        for key, kind in (('velocity_m_s', 'velocity-inlet'), ('mass_flow_kg_s', 'mass-flow-inlet'),
                          ('gauge_pressure', 'pressure-outlet'), ('heat_flux_w_m2', 'wall')):
            if getattr(self, key) is not None and self.kind != kind:
                raise ValueError(f'{key} requires {kind}')
        return self

    def si(self, path: str) -> dict:
        condition = self.model_dump(exclude={'zone', 'zone_id', 'gauge_pressure'}, exclude_none=True)
        if self.gauge_pressure is not None:
            condition['gauge_pressure_pa'] = self.gauge_pressure.si(f'{path}.gauge_pressure', 'Pa', 'kPa', '1000')
        return condition


class Acceptance(_Strict):
    mass_balance_rel_tol: float = Field(ge=0)
    species_balance_rel_tol: float | None = Field(default=None, ge=0)
    species_absolute_tol_kg_s: float | None = Field(default=None, ge=0)
    energy_balance_rel_tol: float | None = Field(default=None, ge=0)
    energy_balance_abs_tol_w: float | None = Field(default=None, ge=0)
    energy_reference_w: float | None = Field(default=None, gt=0)
    mass_flow_rel_tol: float | None = Field(default=None, ge=0)
    heat_load_rel_tol: float | None = Field(default=None, ge=0)


class Resources(_Strict):
    max_cores: int = Field(gt=0)
    max_ram_gb: float = Field(gt=0)
    max_wall_seconds: int | None = Field(default=None, gt=0)
    min_free_disk_gb: float | None = Field(default=None, gt=0)


class SizingBox(_Strict):
    center_m: list[float] = Field(min_length=3, max_length=3)
    radius_m: float = Field(gt=0)
    size_m: float = Field(gt=0)


class MeshRecipe(_Strict):
    method: Literal['fluent-watertight-polyhexcore','gmsh-hxt-bl-poly','external-mesh-import']
    profile: Literal['internal-steady-rans','external-aero-bl','cht-solid-fluid','laminar-channel']
    selectors: dict[str, list[dict]] = Field(default_factory=dict)
    remaining_wall: str | None = None
    max_cells: int = Field(gt=0)
    min_size_m: float | None = Field(default=None,gt=0)
    max_size_m: float | None = Field(default=None,gt=0)
    first_height_m: float | None = Field(default=None,gt=0)
    growth: float | None = Field(default=None,gt=1, le=2)
    layers: int | None = Field(default=None,gt=0, le=100)
    tolerance: float | None = Field(default=None,gt=0, le=.05)
    refinements: list[SizingBox] = Field(default_factory=list, max_length=32)
    producer_tool: str | None = Field(default=None, min_length=1)
    topology: str | None = Field(default=None, min_length=1)
    remaining_attempts: int = Field(default=0, ge=0)
    target_p95: float = Field(gt=0, default=1.)


class FigureStyle(_Strict):
    """Optional publication settings for the worker, independent of the physics."""
    preset: Literal['sci-single-col', 'sci-double-col', 'thesis-cn', 'slide-16x9']
    width_mm: float | None = Field(default=None, ge=75, le=210)
    font_size_pt: float | None = Field(default=None, ge=6, le=12)
    font_en: Literal['Arial', 'Helvetica', 'Times New Roman', 'DejaVu Sans'] | None = None
    field_display: Literal['smooth', 'cell'] | None = None


class SimulationSpec(_Strict):
    schema_version: Literal[2]
    project_slug: str | None = None
    title: str | None = None
    source: Source
    mesh: MeshRecipe | None = None
    physics: Physics
    materials: dict[str, Material | Mixture] = Field(min_length=1, max_length=1)
    solution: Solution | None = None
    figures: list[Literal['contour_2d', 'geometry_locator_sections', 'multi_branch_shared_colorbar', 'boundary_layer_yplus_panel']] | None = None
    figure_style: FigureStyle | None = None
    regions: dict[str, str] = Field(min_length=1)
    boundaries: dict[str, Boundary] = Field(min_length=1)
    characteristic_length: Quantity
    acceptance: Acceptance
    resources: Resources
    confirmed: bool
    origin: str = Field(min_length=1)

    def normalize(self) -> dict:
        source = self.source.si()
        if not self.physics.energy and (self.acceptance.energy_balance_abs_tol_w is not None or self.acceptance.energy_reference_w is not None):
            raise ValueError('energy balance limits require energy')
        if self.figure_style and not self.figures:
            raise ValueError('figure_style requires at least one planned figure')
        if not self.confirmed:
            raise ValueError('physical specification requires confirmation')
        if any(not key.strip() for group in (self.regions, self.materials, self.boundaries) for key in group):
            raise ValueError('empty role or region name')
        if set(self.regions.values()) != set(self.materials):
            raise ValueError('regions must reference the declared material')
        if self.mesh:
            plan = self.mesh
            names=[*self.regions,*(bc.zone for bc in self.boundaries.values())]
            if (len(set(names))!=len(names) or 'interior' in names or any(
                    not re.fullmatch(r'[a-z][a-z0-9_.-]*',name) for name in names)):
                raise ValueError('mesh zones must be distinct Fluent identifiers, independent of physical role names')
            if plan.refinements and plan.method!='gmsh-hxt-bl-poly':
                raise ValueError('local ball sizing requires Gmsh')
            external = plan.method == 'external-mesh-import'
            if (self.source.kind != ('mesh' if external else 'step') or self.source.dimension != 3
                    or len(self.regions) != 1 or not self.resources.max_wall_seconds or not self.resources.min_free_disk_gb):
                raise ValueError('expected one 3D fluid region, matching mesh source, time and disk budgets')
            if not external and (None in (plan.min_size_m,plan.max_size_m,plan.layers,plan.growth,plan.first_height_m,plan.tolerance)
                    or plan.min_size_m > plan.max_size_m or self.source.cell_count is not None
                    or any(not plan.min_size_m <= b.size_m < plan.max_size_m for b in plan.refinements)):
                raise ValueError('STEP requires sizing, layers and CAD tolerances, not a predetermined cell count')
            if external:
                if self.source.cell_count is not None and self.source.cell_count > plan.max_cells:
                    raise ValueError(f'source.cell_count={self.source.cell_count} exceeds mesh.max_cells={plan.max_cells}')
                if not plan.producer_tool or not plan.topology or self.source.coord_unit != 'm' or plan.refinements:
                    raise ValueError('external mesh requires SI provenance and cannot be resized')
            elif (set(plan.selectors) | {plan.remaining_wall}) != set(self.boundaries) or (
                    plan.remaining_wall in plan.selectors or self.boundaries[plan.remaining_wall].kind != 'wall'
                    or not all(plan.selectors.values())):
                raise ValueError('each role requires explicit selectors except the confirmed remaining wall')
        elif self.source.kind == 'step':
            raise ValueError('STEP requires a mesh recipe')
        fluid = next(iter(self.materials.values()))
        mixture = isinstance(fluid, Mixture)
        if self.physics.turbulent_schmidt is not None and (not mixture or self.physics.turbulence == 'laminar'):
            raise ValueError('turbulent Schmidt requires turbulent species transport')
        if self.physics.enhanced_wall and self.physics.turbulence != 'k-epsilon-realizable':
            raise ValueError('enhanced wall treatment requires realizable k-epsilon')
        if mixture and (self.physics.energy or self.acceptance.species_balance_rel_tol is None
                        or len(set(fluid.species)) != len(fluid.species) or not all(fluid.species)):
            raise ValueError('isothermal mixture requires distinct species and a species balance tolerance')
        solution = None
        if self.solution:
            if any(s.monitor for s in self.solution.stages) and not all(s.monitor for s in self.solution.stages):
                raise ValueError('all stages of a monitored solution require a monitor')
            species = fluid.species if mixture else []
            names = equations(self.source.dimension, self.physics.turbulence, self.physics.energy, species)
            solution = self.solution.model_dump(exclude_none=True)
            criteria, sources = residual_plan(
                names, self.solution.residual_criteria,
                [s.monitor.residual_limits for s in self.solution.stages if s.monitor],
                scaling=self.solution.residual_scaling, normalize=self.solution.normalize_residuals)
            solution['residual_criteria'] = criteria
            for stage, frozen in zip(self.solution.stages, solution['stages'], strict=True):
                if stage.monitor:
                    if not all(stage.equations.values()):
                        raise ValueError('monitor requires every coupled residual; no frozen equations')
                    if stage.monitor.recovery and self.solution.coupling not in ('SIMPLE', 'SIMPLEC'):
                        raise ValueError('relaxation recovery requires a segregated flow scheme')
                    monitor = frozen['monitor']
                    monitor.update(policy_version=3, residual_limits=criteria.copy(), residual_sources=sources.copy())
                    targets = stage.monitor.observables or {
                        name: Observable.model_validate(obs) for name, obs in
                        suggested_observables(self.boundaries, self.physics.energy, species).items()}
                    monitor['observables'] = {name: obs.model_dump(exclude_none=True) for name, obs in targets.items()}
                    for name, obs in targets.items():
                        bc = self.boundaries.get(obs.role)
                        if not name or not bc or bc.kind == 'symmetry' or (bc.kind == 'wall' and obs.field != 'heat_rate_w'):
                            raise ValueError('observable requires a named, applicable boundary role')
                        if obs.reference_role is not None:
                            ref = self.boundaries.get(obs.reference_role)
                            if (obs.field != 'pressure_pa' or not ref or ref.kind in ('wall', 'symmetry')
                                    or obs.reference_role == obs.role):
                                raise ValueError('pressure difference requires two distinct flow ports')
                        if obs.field in ('temperature_k', 'heat_rate_w') and not self.physics.energy:
                            raise ValueError('thermal observable requires energy')
                        if obs.field == 'mass_fraction':
                            if not mixture or obs.species not in fluid.species:
                                raise ValueError('unknown monitored species')
                        elif obs.species is not None:
                            raise ValueError('species requires mass_fraction')
            if (self.solution.initialization == 'resume') != (self.source.kind == 'case_data'):
                raise ValueError('resume requires a paired source and forbids reinitialization')
            if self.physics.operating_pressure_pa is None:
                raise ValueError('solution requires an operating pressure')
            if self.source.dimension == 2 and (source['planar_depth_m'] != 1 or source['reference_depth_m'] != 1):
                raise ValueError('solver execution currently supports unit depth only')
        if self.physics.energy and (fluid.specific_heat_j_kg_k is None or fluid.thermal_conductivity_w_m_k is None
                                    or (self.acceptance.energy_balance_rel_tol is None and self.acceptance.energy_balance_abs_tol_w is None)):
            raise ValueError('energy requires heat capacity, conductivity and energy tolerance')
        if self.acceptance.energy_reference_w is not None and self.acceptance.energy_balance_rel_tol is None:
            raise ValueError('energy_reference_w requires a relative tolerance')
        if (self.solution and self.physics.energy and self.acceptance.energy_balance_rel_tol is not None
                and self.acceptance.energy_reference_w is None
                and not any(b.heat_flux_w_m2 for b in self.boundaries.values())):
            raise ValueError('adiabatic balance requires energy_reference_w or an absolute-only tolerance in W')
        zones, ids, conditions, bindings = set(), set(), {}, {}
        for role, bc in self.boundaries.items():
            if bc.zone in zones or (bc.zone_id is not None and bc.zone_id in ids):
                raise ValueError(f'boundaries.{role}: duplicate zone or zone ID')
            flow = bc.kind not in {'wall', 'symmetry'}
            if (bc.mass_fractions is not None) != (mixture and flow):
                raise ValueError(f'boundaries.{role}: specify mass fractions on mixture inlets and outlet backflow only')
            if bc.mass_fractions is not None:
                y = bc.mass_fractions
                if (set(y) != set(fluid.species) or not all(0 <= v <= 1 for v in y.values())
                        or not math.isclose(math.fsum(y.values()), 1., rel_tol=0., abs_tol=1e-9)):
                    raise ValueError(f'boundaries.{role}: named species fractions must close to unity')
            turbulent = flow and self.physics.turbulence != 'laminar'
            if (bc.turbulence_intensity is None) != (bc.viscosity_ratio is None) or (
                    not turbulent and bc.turbulence_intensity is not None):
                raise ValueError(f'boundaries.{role}: invalid turbulence parameter pair')
            if bc.temperature_k is not None and not (flow and self.physics.energy):
                raise ValueError(f'boundaries.{role}: temperature requires a thermal flow port')
            if self.solution:
                if self.physics.energy and ((flow and bc.temperature_k is None) or
                                            (bc.kind == 'wall' and bc.heat_flux_w_m2 is None)):
                    raise ValueError(f'boundaries.{role}: explicit inlet/backflow temperature or wall heat flux required')
                key = {'velocity-inlet': 'velocity_m_s', 'mass-flow-inlet': 'mass_flow_kg_s',
                       'pressure-outlet': 'gauge_pressure'}.get(bc.kind)
                if key and getattr(bc, key) is None:
                    raise ValueError(f'boundaries.{role}.{key} required')
                if turbulent and bc.turbulence_intensity is None:
                    raise ValueError(f'boundaries.{role}: turbulence intensity and viscosity ratio required')
            zones.add(bc.zone)
            ids.add(bc.zone_id)
            if bc.heat_flux_w_m2 is not None and not self.physics.energy:
                raise ValueError(f'boundaries.{role}: heat flux requires energy')
            conditions[role] = bc.si(f'boundaries.{role}')
            bindings[role] = {'zone': bc.zone, 'zone_id': bc.zone_id}
        length = self.characteristic_length.length_m('characteristic_length')
        return {'schema_version': 2, 'source': source, 'bindings': bindings, 'boundaries': conditions,
                'regions': self.regions, 'physics': self.physics.model_dump(exclude_none=True),
                'solution': solution,
                'regime': {'energy': self.physics.energy, 'turbulent': self.physics.turbulence != 'laminar',
                           'compressible': False}, 'fluid': fluid.model_dump(exclude_none=True),
                'operating_point': {'characteristic_length_m': length},
                'tolerances': self.acceptance.model_dump(exclude_none=True),
                'resource_limits': self.resources.model_dump(exclude_none=True),
                **({'mesh': self.mesh.model_dump(exclude_none=True)} if self.mesh else {}),
                **({'figure_style': self.figure_style.model_dump(exclude_none=True)} if self.figure_style else {}),
                **({'figures': self.figures} if self.figures else {})}


def normalize_project(raw: dict) -> tuple[dict, dict]:
    version = raw.get('schema_version', 1)
    if type(version) is not int or version not in (1, 2, 3):
        raise ValueError('schema_version must be 1, 2 or 3')
    if version == 3:
        from .regional_spec import RegionalSpec
        spec = RegionalSpec.model_validate(raw).normalize()
    elif version == 2:
        spec = SimulationSpec.model_validate(raw).normalize()
    else:
        if raw.keys() & {'materials', 'regions', 'interfaces', 'sources', 'metrics'}:
            raise ValueError('schema_version: regional specifications require an explicit supported version')
        spec = raw
    physical = {k: v for k, v in spec.items() if k not in {'title', 'project_slug', 'resource_limits', 'bindings', 'mesh'}}
    if version == 3:
        physical.pop('region_bindings')
        physical.pop('mesh_profile', None)
        physical.pop('execution', None)
        physical.pop('interface_bindings')
    if version in (2, 3):
        physical.pop('figure_style', None)
        physical['source'] = {k: v for k, v in spec['source'].items() if k in ('dimension', 'planar_depth_m')}
    return spec, physical

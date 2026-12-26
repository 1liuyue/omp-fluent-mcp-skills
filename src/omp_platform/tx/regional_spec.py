"""Version 3 regional physics, including an offline transient VOF schedule."""
from __future__ import annotations

import math
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .entities import EntityGroupSpec
from .expressions import NamedExpression
from .measurements import MeasurementSpec, ReferenceValuesSpec
from .spec_fields import Boundary, FigureStyle, MeshRecipe, Quantity, Resources, Solution, Source, SSTOptions, Stage, _Strict
from .engineering import Engineering
from .udf import CompiledSources
from .vof import VOFSpec
from ..convergence.criteria import equations
from .execution_plan import freeze_schedule, resolve_targets


# Role names are stable references; mesh zone names are separate bindings.
Role = Annotated[str, StringConstraints(strip_whitespace=False, pattern=r'^\S+$')]
Positive = Annotated[float, Field(gt=0)]


class TemperatureTable(_Strict):
    """Rows are [K, SI property value]. Never extrapolate a declared range."""
    model: Literal['piecewise-linear']
    data: list[Annotated[list[Positive], Field(min_length=2, max_length=2)]] = Field(min_length=2)

    @model_validator(mode='after')
    def check_order(self):
        from itertools import pairwise
        if any(a[0] >= b[0] for a, b in pairwise(self.data)):
            raise ValueError('temperature knots must be strictly increasing in K')
        return self


class BoussinesqDensity(_Strict):
    """Incompressible Boussinesq buoyancy model (requires energy + gravity_m_s2)."""
    model: Literal['boussinesq']
    reference_density_kg_m3: Positive
    thermal_expansion_1_k: Positive
    operating_temperature_k: Positive


Property = Positive | TemperatureTable
DensityProperty = Positive | TemperatureTable | BoussinesqDensity


class ThermalMaterial(_Strict):
    name: str = Field(min_length=1)
    specific_heat_j_kg_k: Property | None = None


class Fluid(ThermalMaterial):
    kind: Literal['fluid']
    density_kg_m3: DensityProperty
    viscosity_pa_s: Property
    thermal_conductivity_w_m_k: Property | None = None


class Solid(ThermalMaterial):
    kind: Literal['solid']
    thermal_conductivity_w_m_k: Property
    density_kg_m3: Positive | None = None


class PorousMedium(_Strict):
    """Native Fluent Darcy-Forchheimer porous resistance (no UDF compilation required)."""
    viscous_resistance_1_m2: list[Annotated[float, Field(ge=0)]] = Field(min_length=2, max_length=3)
    inertial_resistance_1_m: list[Annotated[float, Field(ge=0)]] = Field(min_length=2, max_length=3)
    laminar_zone: bool | None = None


class MRFZone(_Strict):
    """Steady Multiple Reference Frame (MRF) rotating fluid zone (3D)."""
    omega_rad_s: float
    origin_m: list[float] = Field(min_length=3, max_length=3)
    axis: list[float] = Field(min_length=3, max_length=3)

    @model_validator(mode='after')
    def check_mrf(self):
        if not math.isfinite(self.omega_rad_s) or self.omega_rad_s == 0.0:
            raise ValueError('mrf.omega_rad_s must be finite and non-zero')
        norm = math.sqrt(sum(float(x) * float(x) for x in self.axis))
        if not math.isfinite(norm) or norm <= 0.0:
            raise ValueError('mrf.axis must be a non-zero 3D vector')
        self.axis = [float(x) / norm for x in self.axis]
        return self


class Region(_Strict):
    kind: Literal['fluid', 'solid']
    material: Role
    zone: Role
    porous: PorousMedium | None = None
    mrf: MRFZone | None = None


class Interface(_Strict):
    kind: Literal['thermal-contact', 'fluid-continuity']
    region_a: Role
    region_b: Role
    zone: Role
    shadow_zone: Role | None = None
    connection: Literal['conformal', 'nonconformal'] = 'conformal'
    contact_resistance_m2_k_w: float | None = Field(default=None, ge=0)


class PeriodicPair(_Strict):
    """Declarative translational or rotational periodic boundary pair within a single region."""
    region: Role
    zone: Role
    shadow_zone: Role
    periodic_type: Literal['translational', 'rotational'] = 'translational'

    @model_validator(mode='after')
    def distinct_zones(self):
        if self.zone == self.shadow_zone:
            raise ValueError('periodic pair zone and shadow_zone must be distinct')
        return self


class RegionalBoundary(Boundary):
    shadow_region: Role | None = None
    rotation: MRFZone | None = None
    region: Role
    heat_transfer_coefficient_w_m2_k: Positive | None = None
    ambient_temperature_k: Positive | None = None


class HeatSource(_Strict):
    kind: Literal['energy']
    region: Role
    power_density_w_m3: float


class MomentumSource(_Strict):
    kind: Literal['momentum']
    region: Role
    force_density_n_m3: list[float] = Field(min_length=2, max_length=3)


class Metric(_Strict):
    scope: Literal['region', 'boundary', 'interface']
    role: Role
    field: Literal['temperature_k', 'pressure_pa', 'speed_m_s', 'heat_rate_w', 'mass_flow_kg_s',
                   'volume_m3', 'source_power_w', 'temperature_integral_k_m3']
    reduction: Literal['min', 'max', 'volume_average', 'area_average', 'mass_weighted_average', 'integral']
    reference_role: Role | None = None
    side: Literal['a', 'b'] | None = None
    absolute_tol: Positive
    relative_tol: float = Field(ge=0)


class RegionalPhysics(_Strict):
    sst_options: SSTOptions | None = None
    time_mode: Literal['steady', 'transient']
    solver: Literal['pressure-based', 'conduction']
    energy: bool
    radiation: Literal['off', 'p1', 'do'] | None = None
    turbulence: Literal['laminar', 'sst-k-omega', 'k-epsilon-realizable'] | None = None
    operating_pressure_pa: Positive | None = None
    gravity_m_s2: list[float] | None = Field(default=None, min_length=2, max_length=3)

    @model_validator(mode='after')
    def check_radiation(self):
        if self.sst_options and self.turbulence != 'sst-k-omega':
            raise ValueError('sst_options requires sst-k-omega')
        if self.radiation in ('p1', 'do') and not self.energy:
            raise ValueError('radiation model requires energy=true')
        return self


CONTACT_LIMITS = dict(contact_jump_abs_tol_k=1e-6, contact_jump_rel_tol=1e-6)


class BalanceLimits(_Strict):
    contact_jump_abs_tol_k: float | None = Field(default=None, ge=0)
    closed_section_abs_tol_kg_s: float | None = Field(default=None, gt=0)
    closed_section_rel_tol: float | None = Field(default=None, gt=0, lt=1)
    contact_jump_rel_tol: float | None = Field(default=None, ge=0)
    mass_balance_rel_tol: float | None = Field(default=None, ge=0)
    energy_balance_rel_tol: float | None = Field(default=None, ge=0)
    energy_balance_abs_tol_w: float | None = Field(default=None, ge=0)
    energy_reference_w: Positive | None = None


class RegionalStage(Stage):
    relaxation: dict[Literal['pressure', 'mom', 'k', 'omega', 'epsilon', 'turb-viscosity'], Annotated[float, Field(gt=0, le=1)]] | None = None

    @model_validator(mode='after')
    def reject_transient_fields_in_steady_regional(self):
        if self.time_mode == 'transient' or any(
            v is not None
            for v in (
                self.time_step_s,
                self.num_time_steps,
                self.max_iter_per_step,
                self.transient_formulation,
                self.batch_time_steps,
                self.transient_monitor,
            )
        ):
            raise ValueError('regional steady stage forbids transient time-step fields')
        return self


class VOFTransientStage(Stage):
    """One backward-Euler sample per step so phase transport can be audited."""
    time_mode: Literal['transient']
    transient_formulation: Literal['first-order-implicit']
    batch_time_steps: Literal[1]

    @model_validator(mode='after')
    def require_phase_sampling(self):
        tm = self.transient_monitor
        if (not tm or tm.batch_time_steps != 1 or tm.max_cfl is None or self.inherit_solution
                or self.iterations != self.num_time_steps * self.max_iter_per_step):
            raise ValueError('transient VOF requires per-step monitoring, CFL inputs and a fresh time budget')
        from ..convergence.transient import check_cfl_budget
        check = check_cfl_budget(dt_s=self.time_step_s, velocity_m_s=tm.characteristic_velocity_m_s,
                                 min_cell_size_m=tm.min_cell_size_m, max_cfl=tm.max_cfl)
        if check['cfl'] > tm.max_cfl:
            raise ValueError('cfl_budget_exceeded')
        return self


class RegionalSolution(Solution):
    stages: list[RegionalStage | VOFTransientStage] = Field(min_length=1)


class SectionCut(_Strict):
    name: str = Field(pattern='^[a-z][a-z0-9_-]{0,31}$')
    axis: Literal[0, 1, 2]
    origin_m: list[float] = Field(min_length=2, max_length=3)


class RegionalSpec(_Strict):
    """No solution schedule or mesher is implied by validation."""
    schema_version: Literal[3]
    execution: Literal['regional_setup', 'regional_solve'] | None = None
    udf: CompiledSources | None = None
    vof: VOFSpec | None = None
    mesh_profile: Literal['cht-solid-fluid', 'laminar-channel', 'ftm-dirty-geometry'] | None = None
    mesh_interfaces_mode: Literal['explicit', 'prepaired-nci'] | None = None
    mesh: MeshRecipe | None = None
    solution: RegionalSolution | None = None
    figures: list[Literal['convergence_dashboard']] | None = None
    figure_style: FigureStyle | None = None
    engineering: Engineering | None = None
    closed_sections: list[SectionCut] = Field(default_factory=list, max_length=32)
    named_expressions: dict[Role, NamedExpression] = Field(default_factory=dict, max_length=64)
    project_slug: str | None = None
    title: str | None = None
    source: Source
    physics: RegionalPhysics
    materials: dict[Role, Annotated[Fluid | Solid, Field(discriminator='kind')]] = Field(min_length=1)
    regions: dict[Role, Region] = Field(min_length=1)
    interfaces: dict[Role, Interface] = Field(default_factory=dict)
    periodic_pairs: dict[Role, PeriodicPair] = Field(default_factory=dict)
    boundaries: dict[Role, RegionalBoundary] = Field(min_length=1)
    sources: dict[Role, Annotated[HeatSource | MomentumSource, Field(discriminator='kind')]] = Field(default_factory=dict)
    metrics: dict[Role, Metric] = Field(default_factory=dict)
    entity_groups: dict[Role, EntityGroupSpec] = Field(default_factory=dict)
    reference_values: ReferenceValuesSpec | None = None
    measurements: dict[Role, MeasurementSpec] = Field(default_factory=dict)
    characteristic_length: Quantity
    acceptance: BalanceLimits
    resources: Resources
    confirmed: bool
    origin: str = Field(min_length=1)

    def _region(self, role: str, path: str) -> Region:
        if role not in self.regions:
            raise ValueError(f'{path}: unknown region')
        return self.regions[role]

    def _check_materials(self) -> bool:
        physics = self.physics
        for role, region in self.regions.items():
            material = self.materials.get(region.material)
            if not material or material.kind != region.kind:
                raise ValueError(f'regions.{role}.material: expected a declared {region.kind} material')
            if region.porous is not None:
                if region.kind != 'fluid':
                    raise ValueError(f'regions.{role}.porous: porous medium requires a fluid region')
                if (len(region.porous.viscous_resistance_1_m2) != self.source.dimension
                        or len(region.porous.inertial_resistance_1_m) != self.source.dimension):
                    raise ValueError(f'regions.{role}.porous: resistance vector length must match source.dimension')
                if not any(v > 0 for v in region.porous.viscous_resistance_1_m2) and not any(v > 0 for v in region.porous.inertial_resistance_1_m):
                    raise ValueError(f'regions.{role}.porous: require at least one positive viscous or inertial resistance')
            if region.mrf is not None:
                if region.kind != 'fluid':
                    raise ValueError(f'regions.{role}.mrf: MRF requires a fluid region')
                if self.source.dimension != 3:
                    raise ValueError(f'regions.{role}.mrf: steady MRF requires a 3D mesh')
        assigned = {r.material for r in self.regions.values()}
        if self.vof:
            assigned.add(self.vof.secondary)
        if assigned != self.materials.keys():
            raise ValueError('materials: every material must be assigned to a region')
        boussinesq_op_temps: set[float] = set()
        for role, material in self.materials.items():
            if isinstance(material, Solid):
                if not physics.energy:
                    raise ValueError(f'materials.{role}: solid conduction requires energy')
            else:
                if physics.energy and (material.specific_heat_j_kg_k is None or material.thermal_conductivity_w_m_k is None):
                    raise ValueError(f'materials.{role}: thermal fluid requires heat capacity and conductivity')
                if isinstance(material.density_kg_m3, BoussinesqDensity):
                    if not physics.energy or physics.gravity_m_s2 is None:
                        raise ValueError(f'materials.{role}.density_kg_m3: boussinesq requires energy and physics.gravity_m_s2')
                    boussinesq_op_temps.add(float(material.density_kg_m3.operating_temperature_k))
        if len(boussinesq_op_temps) > 1:
            raise ValueError('materials: all Boussinesq fluids must share one global operating_temperature_k')
        flow = any(r.kind == 'fluid' for r in self.regions.values())
        closed = flow and all(bc.kind in ('wall', 'symmetry') for bc in self.boundaries.values())
        if closed and self.acceptance.mass_balance_rel_tol is not None:
            raise ValueError('Closed loops use closed_section_abs_tol_kg_s, not inlet-based balance')
        if not closed and (
            self.acceptance.closed_section_abs_tol_kg_s is not None
            or self.acceptance.closed_section_rel_tol is not None
        ):
            raise ValueError('closed_section tolerances require a closed fluid loop')
        if flow:
            if physics.solver != 'pressure-based' or physics.turbulence is None or physics.operating_pressure_pa is None:
                raise ValueError('physics: fluid regions require pressure-based flow, turbulence and operating pressure')
            if physics.gravity_m_s2 is not None:
                if len(physics.gravity_m_s2) != self.source.dimension:
                    raise ValueError('physics.gravity_m_s2: length must match source.dimension')
                if not all(math.isfinite(g) for g in physics.gravity_m_s2) or not any(abs(g) > 0 for g in physics.gravity_m_s2):
                    raise ValueError('physics.gravity_m_s2: require finite non-zero gravity vector')
        elif physics.solver != 'conduction' or physics.turbulence is not None or physics.operating_pressure_pa is not None:
            raise ValueError('physics: solids alone require conduction without flow settings')
        elif physics.gravity_m_s2 is not None:
            raise ValueError('physics.gravity_m_s2: gravity applies only to fluid regions')
        if not self.vof and (self.acceptance.mass_balance_rel_tol is not None) != (flow and not closed):
            raise ValueError('acceptance.mass_balance_rel_tol: required only for open fluid circuits')
        relative = self.acceptance.energy_balance_rel_tol is not None
        if closed and (self.acceptance.closed_section_abs_tol_kg_s is None or len(self.closed_sections) < 2
                       or len({s.name for s in self.closed_sections}) != len(self.closed_sections)
                       or len({s.axis for s in self.closed_sections}) < 2):
            raise ValueError('Closed loops require closed_section_abs_tol_kg_s and at least two orthogonal cuts')
        if not closed and self.closed_sections:
            raise ValueError('closed_sections apply to closed fluid loops')
        if closed and any(len(s.origin_m) != self.source.dimension for s in self.closed_sections):
            raise ValueError('closed_sections origin_m must match source.dimension')
        if (relative or self.acceptance.energy_balance_abs_tol_w is not None) != physics.energy:
            raise ValueError('acceptance: an energy tolerance is required only with energy')
        if self.acceptance.energy_reference_w is not None and not relative:
            raise ValueError('energy_reference_w requires a relative tolerance')
        return flow and physics.turbulence != 'laminar'

    def _check_temperature_ranges(self) -> None:
        ranges = {}
        for role, material in self.materials.items():
            for key, prop in material:
                if not isinstance(prop, TemperatureTable):
                    continue
                if not self.physics.energy:
                    raise ValueError(f'materials.{role}.{key}: temperature law requires energy')
                low, high = ranges.get(role, (0., math.inf))
                low, high = max(low, prop.data[0][0]), min(high, prop.data[-1][0])
                if low >= high:
                    raise ValueError(f'materials.{role}: no common temperature range')
                ranges[role] = low, high
        for role, bc in self.boundaries.items():
            bounds = ranges.get(self.regions[bc.region].material)
            if bounds and bc.temperature_k is not None and not bounds[0] <= bc.temperature_k <= bounds[1]:
                raise ValueError(f'boundaries.{role}.temperature_k: outside material temperature range')

    def _check_interfaces(self) -> None:
        for name, face in self.interfaces.items():
            path = f'interfaces.{name}'
            a = self._region(face.region_a, path + '.region_a')
            b = self._region(face.region_b, path + '.region_b')
            if face.region_a == face.region_b:
                raise ValueError(f'{path}: interface requires two distinct regions')
            if face.connection == 'nonconformal' and not face.shadow_zone:
                raise ValueError(f'{path}.shadow_zone: nonconformal connection needs both face zones')
            if face.connection == 'conformal' and face.kind == 'fluid-continuity' and face.shadow_zone:
                raise ValueError(f'{path}: conformal fluid continuity has one interior face zone')
            if face.kind == 'thermal-contact':
                if not self.physics.energy or face.contact_resistance_m2_k_w is None:
                    raise ValueError(f'{path}: specify energy and contact resistance (zero for perfect contact)')
            elif a.kind != 'fluid' or a.material != b.material or face.contact_resistance_m2_k_w is not None:
                raise ValueError(f'{path}: continuity requires the same fluid on both sides and no contact resistance')

    def _conditions(self, turbulent: bool) -> dict:
        conditions = {}
        for role, bc in self.boundaries.items():
            path = f'boundaries.{role}'
            region = self._region(bc.region, path + '.region')
            port = bc.kind not in ('wall', 'symmetry')
            if port and region.kind != 'fluid':
                raise ValueError(f'{path}: flow port on solid region')
            if bc.mass_fractions is not None:
                raise ValueError(f'{path}.mass_fractions: regional materials do not model species')
            has_turb_len = bc.viscosity_ratio is not None or bc.hydraulic_diameter_m is not None
            if (bc.turbulence_intensity is not None) != (turbulent and port) or has_turb_len != (turbulent and port):
                raise ValueError(f'{path}: turbulence pair required only for turbulent flow ports')
            if (bc.heat_transfer_coefficient_w_m2_k is None) != (bc.ambient_temperature_k is None):
                raise ValueError(f'{path}: convection requires both coefficient and ambient temperature')
            modes = sum(v is not None for v in (bc.temperature_k, bc.heat_flux_w_m2, bc.ambient_temperature_k))
            thermal = self.physics.energy and bc.kind != 'symmetry'
            if modes != int(thermal) or (port and thermal and bc.temperature_k is None):
                raise ValueError(f'{path}: use one thermal wall condition or port temperature only with energy')
            required = {'velocity-inlet': 'velocity_m_s', 'mass-flow-inlet': 'mass_flow_kg_s',
                        'pressure-inlet': 'total_pressure', 'pressure-outlet': 'gauge_pressure'}.get(bc.kind)
            if required and getattr(bc, required) is None:
                raise ValueError(f'{path}.{required}: required')
            conditions[role] = bc.si(path)
            if bc.shadow_region is not None:
                peer = self._region(bc.shadow_region, path + '.shadow_region')
                if (bc.kind != 'wall' or self.physics.energy or self.vof or bc.shadow_region == bc.region
                        or peer.kind != 'fluid' or region.kind != 'fluid' or bc.rotation is not None
                        or bc.wall_velocity_m_s is not None or bc.shear_condition == 'specified-shear'
                        or self.mesh_interfaces_mode == 'prepaired-nci'):
                    raise ValueError(f'{path}.shadow_region requires two distinct isothermal fluid regions '
                                     'with stationary no-slip wall conditions on both sides')
            if bc.rotation is not None:
                if (bc.kind != 'wall' or region.kind != 'fluid' or self.source.dimension != 3
                        or bc.wall_motion is not None or bc.wall_velocity_m_s is not None or bc.shear_stress_pa is not None
                        or bc.shear_condition == 'specified-shear'):
                    raise ValueError(f'{path}.rotation requires a 3D no-slip fluid wall without translation')
                conditions[role]['rotation'] = bc.rotation.model_dump()
            elif bc.wall_velocity_m_s is not None:
                if (bc.kind != 'wall' or region.kind != 'fluid'
                        or len(bc.wall_velocity_m_s) != self.source.dimension
                        or not any(abs(v) > 0 for v in bc.wall_velocity_m_s)):
                    raise ValueError(f'{path}.wall_velocity_m_s: requires fluid wall and one nonzero component per dimension')
                conditions[role]['wall_velocity_m_s'] = list(bc.wall_velocity_m_s)
            elif bc.kind == 'wall' and region.kind == 'fluid':
                conditions[role]['wall_velocity_m_s'] = [0.0] * self.source.dimension
            if bc.shear_stress_pa is not None:
                if region.kind != 'fluid' or len(bc.shear_stress_pa) != self.source.dimension:
                    raise ValueError(f'{path}.shear_stress_pa: requires fluid wall and length matching source.dimension')
            for field in ('gauge_pressure', 'total_pressure', 'supersonic_initial_gauge_pressure'):
                if getattr(bc, field) is None:
                    continue
                value = conditions[role][field + '_pa']
                if not isinstance(value, (int, float)):
                    raise ValueError(f'{path}.{field}: regional steady pressure must be constant')
                absolute = self.physics.operating_pressure_pa + value
                if not math.isfinite(absolute) or absolute <= 0:
                    raise ValueError(f'{path}.{field}: expected positive finite absolute pressure')
        return conditions

    def _check_solid_temperature_reference(self) -> None:
        # A steady all-Neumann solid component cannot determine absolute temperature.
        pending = {name for name, region in self.regions.items() if region.kind == 'solid'}
        if not pending:
            return
        adjacent = {name: set() for name in pending}
        for face in self.interfaces.values():
            a, b = face.region_a, face.region_b
            if a in adjacent:
                adjacent[a].add(b)
            if b in adjacent:
                adjacent[b].add(a)
        references = {bc.region for bc in self.boundaries.values()
                      if bc.temperature_k is not None or bc.heat_transfer_coefficient_w_m2_k is not None}
        while pending:
            component = set()
            stack = [pending.pop()]
            anchored = False
            while stack:
                role = stack.pop()
                component.add(role)
                if role in references:
                    anchored = True
                for other in adjacent[role]:
                    if other not in adjacent:
                        # A coupled fluid may carry heat out. Do not diagnose it as an isolated solid.
                        anchored = True
                    elif other in pending:
                        pending.remove(other)
                        stack.append(other)
            if not anchored:
                raise ValueError(f'regions.{min(component)}: steady solid component {sorted(component)} '
                                 'requires a temperature or convection boundary')

    def _check_sources(self) -> None:
        for name, source in self.sources.items():
            path = f'sources.{name}'
            region = self._region(source.region, path + '.region')
            if isinstance(source, HeatSource):
                if not self.physics.energy:
                    raise ValueError(f'{path}: heat source requires energy')
            elif region.kind != 'fluid' or len(source.force_density_n_m3) != self.source.dimension:
                raise ValueError(f'{path}: momentum requires a fluid and one component per spatial dimension')

    def _check_metrics(self) -> None:
        targets = {'region': self.regions, 'boundary': self.boundaries, 'interface': self.interfaces}
        for name, metric in self.metrics.items():
            path = f'metrics.{name}'
            target = targets[metric.scope].get(metric.role)
            if target is None:
                raise ValueError(f'{path}.role: unknown {metric.scope}')
            sided = target.kind == 'thermal-contact' and metric.field == 'temperature_k'
            if metric.side is not None and not sided:
                raise ValueError(f'{path}.side: only valid for thermal interface temperatures')
            if sided and target.contact_resistance_m2_k_w and metric.side is None:
                raise ValueError(f'{path}.side: specify the side of the temperature jump')
            volume = metric.scope == 'region'
            port = metric.scope == 'boundary' and target.kind not in ('wall', 'symmetry')
            through = port or target.kind == 'fluid-continuity'
            if metric.field in ('volume_m3', 'source_power_w', 'temperature_integral_k_m3'):
                if (not volume or metric.reduction != 'integral' or metric.reference_role is not None
                        or (metric.field != 'volume_m3' and not self.physics.energy)):
                    raise ValueError(f'{path}: expected regional integral')
                continue
            thermal = metric.field in ('temperature_k', 'heat_rate_w')
            if thermal and not self.physics.energy:
                raise ValueError(f'{path}: thermal metric requires energy')
            if not thermal and not (through or target.kind == 'fluid'):
                raise ValueError(f'{path}: flow metric requires a fluid region or flow surface')
            if metric.field in ('mass_flow_kg_s', 'heat_rate_w'):
                if volume or metric.reduction != 'integral' or target.kind == 'symmetry':
                    raise ValueError(f'{path}: rates require a non-symmetry surface integral')
            elif metric.reduction not in ('min', 'max', 'volume_average' if volume else 'area_average'):
                if metric.reduction != 'mass_weighted_average' or not through:
                    raise ValueError(f'{path}.reduction: incompatible weighting for target')
            if metric.reference_role is not None:
                ref = self.boundaries.get(metric.reference_role)
                if (not port or metric.field != 'pressure_pa' or metric.role == metric.reference_role
                        or not ref or ref.kind in ('wall', 'symmetry')):
                    raise ValueError(f'{path}.reference_role: pressure difference requires two distinct flow ports')

    @model_validator(mode='after')
    def validate_regional_time(self):
        stages = self.solution.stages if self.solution else []
        if self.physics.time_mode == 'transient':
            if not self.vof or len(stages) != 1 or not isinstance(stages[0], VOFTransientStage):
                raise ValueError('regional transient requires one explicit transient VOF stage')
            fft_key = stages[0].transient_monitor.fft_measurement
            if fft_key and fft_key not in self.measurements:
                raise ValueError('unknown transient VOF measurement')
        elif any(isinstance(stage, VOFTransientStage) for stage in stages):
            raise ValueError('regional steady stage forbids transient time-step fields')
        return self

    def _schedule(self) -> dict:
        if self.execution != 'regional_solve':
            if self.solution is not None or self.engineering is not None:
                raise ValueError('solution requires regional_solve')
            return {}
        sol = self.solution
        if sol is None or sol.initialization == 'resume' or sol.initial_relaxation:
            raise ValueError('regional_solve requires a fresh standard or hybrid initialization')
        monitors = {}
        for name, entry in self.measurements.items():
            if entry.absolute_tol is None and entry.relative_tol is None:
                continue
            if (entry.kind not in ('surface', 'force') or entry.per_zone
                    or entry.absolute_tol is None or entry.relative_tol is None):
                raise ValueError(f'measurements.{name}: provide both tolerances for a scalar surface or force report')
            monitors[name] = dict(absolute_tol=entry.absolute_tol, relative_tol=entry.relative_tol)
        if not self.metrics and not monitors:
            raise ValueError('regional_solve requires explicit engineering metrics or monitored reports')
        if not self.vof and not self.physics.energy and self.acceptance.mass_balance_rel_tol is None:
            raise ValueError('isothermal regional_solve requires open-port mass balance')
        conduction = self.physics.solver == 'conduction'
        if conduction and (sol.coupling or sol.initialization != 'standard'):
            raise ValueError('solid conduction requires standard initialization and no pressure coupling')
        names = ['energy'] if conduction else equations(self.source.dimension, self.physics.turbulence, self.physics.energy)
        if self.vof:
            names.append('vf-' + self.vof.secondary)
        schemes = {}
        for stage in sol.stages:
            monitor = stage.monitor
            transient = isinstance(stage, VOFTransientStage)
            if not transient and (not monitor or monitor.observables or monitor.recovery):
                raise ValueError('regional stages require monitoring via metrics without recovery')
            required = {'flow': not conduction, 'temperature': self.physics.energy}
            if not stage.equations.items() <= required.items():
                raise ValueError('regional stages cannot disable monitored equations or enable nonphysical equations')
            if not transient and stage.relaxation is not None:
                if not stage.relaxation or conduction or sol.coupling not in ('SIMPLE', 'SIMPLEC'):
                    raise ValueError('regional stage relaxation requires segregated flow and nonempty settings')
                allowed = {'pressure', 'mom'}
                if self.physics.turbulence != 'laminar':
                    allowed.update(('k', 'turb-viscosity', 'omega' if self.physics.turbulence == 'sst-k-omega' else 'epsilon'))
                if not stage.relaxation.keys() <= allowed:
                    raise ValueError('relaxation requires an active turbulence equation')
            schemes.update(stage.discretization)
        if 'first-order-upwind' in schemes.values():
            raise ValueError('regional final stage must restore second order')
        schedule = freeze_schedule(sol, names, None if conduction else self.physics.turbulence)
        targets = {name: metric.model_dump(exclude_none=True) for name, metric in self.metrics.items()}
        if self.engineering:
            self.engineering.compile(targets)
            targets.update({k:v.model_dump(exclude_none=True) for k,v in self.engineering.derived.items()})
        if monitors.keys() & targets.keys():
            raise ValueError('monitored measurement conflicts with a regional metric')
        targets.update(monitors)
        for stage in schedule['stages']:
            if 'monitor' in stage:
                stage['monitor']['observables'] = targets
        return {'solution': schedule}

    def normalize(self) -> dict:
        if not self.confirmed:
            raise ValueError('confirmed: physical specification requires confirmation')
        if self.figure_style and not self.figures:
            raise ValueError('figure_style requires at least one planned figure')
        if self.figures and self.execution != 'regional_solve':
            raise ValueError('figures require regional_solve')
        if self.source.dimension == 2 and self.source.planar_depth is None:
            raise ValueError('planar_depth required only for planar 2D')
        if self.mesh is not None:
            if (self.source.kind != 'cad' or self.mesh.method != 'fluent-watertight-polyhexcore'
                    or self.mesh.workflow_type is None or not self.mesh.workflow_tasks
                    or self.source.dimension != 3):
                raise ValueError('regional mesh requires 3D cad source with fluent-watertight-polyhexcore declarative workflow')
        elif self.source.kind == 'cad':
            raise ValueError('CAD source requires a mesh recipe')
        if self.vof:
            self.vof.validate_project(self)
        turbulent = self._check_materials()
        self._check_interfaces()
        zones = set()
        ids = set()
        covered = {bc.region for bc in self.boundaries.values()}
        for face in self.interfaces.values():
            covered.update((face.region_a, face.region_b))
        for role, pair in self.periodic_pairs.items():
            self._region(pair.region, f'periodic_pairs.{role}.region')
            covered.add(pair.region)
        if self.regions.keys() - covered:
            raise ValueError('regions: each region needs a boundary or an interface')
        for group in ('regions', 'interfaces', 'periodic_pairs', 'boundaries'):
            for role, item in getattr(self, group).items():
                for zone in (item.zone, getattr(item, 'shadow_zone', None)):
                    if zone is None:
                        continue
                    if zone in zones:
                        raise ValueError(f'{group}.{role}: duplicate zone binding')
                    zones.add(zone)
                if isinstance(item, RegionalBoundary) and item.zone_id is not None:
                    if item.zone_id in ids:
                        raise ValueError(f'boundaries.{role}: duplicate zone ID')
                    ids.add(item.zone_id)
        conditions = self._conditions(turbulent)
        self._check_solid_temperature_reference()
        self._check_temperature_ranges()
        self._check_sources()
        self._check_metrics()
        limits = self.acceptance.model_dump(exclude_none=True)
        if any(face.kind == 'thermal-contact' for face in self.interfaces.values()):
            limits = {**CONTACT_LIMITS, **limits}
        elif self.acceptance.contact_jump_abs_tol_k is not None or self.acceptance.contact_jump_rel_tol is not None:
            raise ValueError('contact jump tolerances require a thermal contact')
        bindings = {k: dict(zone=v.zone, zone_id=v.zone_id) for k, v in self.boundaries.items()}
        region_bindings = {k: v.zone for k, v in self.regions.items()}
        iface_map = {k: v.model_dump(exclude_none=True) for k, v in self.interfaces.items()}
        reg_map = {k: v.model_dump(exclude_none=True) for k, v in self.regions.items()}
        resolved_groups, ref_dump, resolved_measurements = resolve_targets(
            self, conditions, bindings, reg_map, region_bindings=region_bindings, interfaces=iface_map)
        return dict(schema_version=3, source=self.source.si(), physics=self.physics.model_dump(exclude_none=True),
                    **({'execution': self.execution} if self.execution else {}),
                    **({'udf': self.udf.model_dump()} if self.udf else {}),
                    **({'vof': self.vof.model_dump(exclude_none=True)} if self.vof else {}),
                    **({'engineering': self.engineering.model_dump(exclude_none=True)} if self.engineering else {}),
                    **({'closed_sections': [s.model_dump() for s in self.closed_sections]} if self.closed_sections else {}),
                    **({'named_expressions': {k: v.model_dump() for k, v in self.named_expressions.items()}} if self.named_expressions else {}),
                    **({'periodic_pairs': {k: v.model_dump() for k, v in self.periodic_pairs.items()}} if self.periodic_pairs else {}),
                    **({'entity_groups': {k: v.model_dump(exclude_none=True) for k, v in self.entity_groups.items()},
                        'resolved_entity_groups': resolved_groups} if self.entity_groups else {}),
                    **({'reference_values': ref_dump} if ref_dump else {}),
                    **({'measurements': resolved_measurements} if resolved_measurements else {}),
                    **({'mesh_profile': self.mesh_profile} if self.mesh_profile else {}),
                    **({'mesh_interfaces_mode': self.mesh_interfaces_mode} if self.mesh_interfaces_mode else {}),
                    **({'mesh': self.mesh.model_dump(exclude_none=True)} if self.mesh else {}),
                    **({'figures': self.figures} if self.figures else {}),
                    **({'figure_style': self.figure_style.model_dump(exclude_none=True)} if self.figure_style else {}),
                    **self._schedule(),
                    regime=dict(energy=self.physics.energy, turbulent=turbulent, compressible=False),
                    operating_point=dict(characteristic_length_m=self.characteristic_length.length_m('characteristic_length')),
                    tolerances=limits, resource_limits=self.resources.model_dump(exclude_none=True),
                    materials={k: v.model_dump(exclude_none=True) for k, v in self.materials.items()},
                    regions={
                        k: {
                            **v.model_dump(exclude={'zone', 'porous'}),
                            'porous': v.porous.model_dump(exclude_none=True) if v.porous is not None else None,
                        }
                        for k, v in self.regions.items()
                    },
                    region_bindings=region_bindings,
                    interfaces={k: v.model_dump(exclude={'zone', 'shadow_zone', 'connection'}, exclude_none=True) for k, v in self.interfaces.items()},
                    interface_bindings={k: v.model_dump(include={'zone', 'shadow_zone', 'connection'}, exclude_none=True) for k, v in self.interfaces.items()},
                    boundaries=conditions, bindings=bindings,
                    sources={k: v.model_dump() for k, v in self.sources.items()},
                    metrics={k: v.model_dump(exclude_none=True) for k, v in self.metrics.items()})

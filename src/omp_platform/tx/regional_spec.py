"""Version 3: unified regional physics (steady/transient, single/multi-region), solver-independent."""
from __future__ import annotations

import math
from typing import Annotated, Any, Literal

from pydantic import Field, StringConstraints, model_validator

from .entities import EntityGroupSpec
from .expressions import NamedExpression
from .far_field import far_field_reference
from .measurements import MeasurementSpec, ReferenceValuesSpec
from .spec_fields import (
    Boundary,
    FigureStyle,
    MeshRecipe,
    Quantity,
    RelaxationFactor,
    RelaxationField,
    Resources,
    Solution,
    Source,
    Stage,
    SutherlandViscosity,
    _Strict,
    boundary_scalars,
    check_absolute_pressures,
    unit_direction,
)
from .engineering import Engineering
from .udf import CompiledSources
from ..convergence.criteria import equations, joint_monitor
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
    density_law: Literal['constant', 'ideal-gas'] | None = None
    density_kg_m3: DensityProperty | None = None
    molecular_weight_kg_kmol: Positive | None = None
    viscosity_law: Literal['constant', 'sutherland'] | None = None
    viscosity_pa_s: Property | None = None
    sutherland: SutherlandViscosity | None = None
    thermal_conductivity_w_m_k: Property | None = None

    @model_validator(mode='after')
    def check_fluid_laws(self):
        if self.density_law == 'ideal-gas':
            if isinstance(self.density_kg_m3, (TemperatureTable, BoussinesqDensity)):
                raise ValueError('ideal-gas density_law cannot combine with tabular or boussinesq density_kg_m3')
        elif self.density_kg_m3 is None:
            raise ValueError('fluid requires density_kg_m3 unless density_law="ideal-gas"')
        if self.viscosity_law == 'sutherland':
            if self.sutherland is None:
                self.sutherland = SutherlandViscosity()
        else:
            if self.viscosity_pa_s is None:
                raise ValueError('fluid requires viscosity_pa_s unless viscosity_law="sutherland"')
            if self.sutherland is not None:
                raise ValueError('sutherland parameters require viscosity_law="sutherland"')
        return self


class RegionalMixture(ThermalMaterial):
    kind: Literal['mixture']
    species: list[str] = Field(min_length=2)
    density_law: Literal['volume-weighted-mixing-law', 'incompressible-ideal-gas', 'ideal-gas']
    fluent_database_mixture: str | None = Field(default=None, min_length=1)
    viscosity_pa_s: Property | None = None
    diffusivity_m2_s: Positive | None = None
    thermal_conductivity_w_m_k: Property | None = None

    @model_validator(mode='after')
    def check_mixture(self):
        if len(set(self.species)) != len(self.species) or not all(self.species):
            raise ValueError('mixture requires distinct non-empty species names')
        if not self.fluent_database_mixture and (self.viscosity_pa_s is None or self.diffusivity_m2_s is None):
            raise ValueError('mixture without fluent_database_mixture requires viscosity_pa_s and diffusivity_m2_s')
        return self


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
        if not any(self.axis):
            raise ValueError('mrf.axis must be a non-zero 3D vector')
        self.axis = unit_direction(self.axis, "mrf.axis")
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
    time_mode: Literal['steady', 'transient']
    transient_formulation: Literal['first-order-implicit', 'second-order-implicit'] | None = None
    solver: Literal['pressure-based', 'density-based-implicit', 'density-based-explicit', 'conduction']
    two_dim_space: Literal['planar', 'axisymmetric'] | None = None
    energy: bool
    viscous_heating: Literal[True] | None = None
    compressible: bool | None = None
    radiation: Literal['off', 'p1', 'do'] | None = None
    turbulence: Literal['laminar', 'sst-k-omega', 'k-epsilon-realizable', 'spalart-allmaras'] | None = None
    turbulent_schmidt: Positive | None = None
    enhanced_wall: Literal[True] | None = None
    reactions: Literal['off', 'eddy-dissipation', 'finite-rate-eddy-dissipation'] | None = None
    operating_pressure_pa: Positive | None = None
    gravity_m_s2: list[float] | None = Field(default=None, min_length=2, max_length=3)

    @model_validator(mode='after')
    def check_physics_modes(self):
        if self.transient_formulation is not None and self.time_mode != 'transient':
            raise ValueError('transient_formulation requires time_mode="transient"')
        if self.radiation in ('p1', 'do') and not self.energy:
            raise ValueError('radiation model requires energy=true')
        if self.solver.startswith('density-based') and not self.compressible:
            raise ValueError('density-based solver requires compressible=true')
        if self.compressible and not self.energy:
            raise ValueError('compressible ideal-gas flow requires energy=true')
        if self.viscous_heating and (self.solver != 'pressure-based' or not self.compressible):
            raise ValueError('explicit viscous_heating requires pressure-based compressible flow')
        if self.enhanced_wall and self.turbulence != 'k-epsilon-realizable':
            raise ValueError('enhanced wall treatment requires realizable k-epsilon')
        if self.compressible and self.operating_pressure_pa is None:
            raise ValueError('compressible flow requires operating_pressure_pa')
        return self


CONTACT_LIMITS = dict(contact_jump_abs_tol_k=1e-6, contact_jump_rel_tol=1e-6)


class BalanceLimits(_Strict):
    contact_jump_abs_tol_k: float | None = Field(default=None, ge=0)
    closed_section_abs_tol_kg_s: float | None = Field(default=None, gt=0)
    closed_section_rel_tol: float | None = Field(default=None, gt=0, lt=1)
    contact_jump_rel_tol: float | None = Field(default=None, ge=0)
    mass_balance_rel_tol: float | None = Field(default=None, ge=0)
    species_balance_rel_tol: Positive | None = None
    energy_balance_rel_tol: float | None = Field(default=None, ge=0)
    energy_balance_abs_tol_w: float | None = Field(default=None, ge=0)
    energy_reference_w: Positive | None = None


class RegionalStage(Stage):
    relaxation: dict[Literal['pressure', 'mom'] | RelaxationField, RelaxationFactor] | None = None


class RegionalSolution(Solution):
    stages: list[RegionalStage] = Field(min_length=1)


class SectionCut(_Strict):
    name: str = Field(pattern='^[a-z][a-z0-9_-]{0,31}$')
    axis: Literal[0, 1, 2]
    origin_m: list[float] = Field(min_length=2, max_length=3)


class RegionalSpec(_Strict):
    """No solution schedule or mesher is implied by validation."""
    schema_version: Literal[3]
    execution: Literal['regional_setup', 'regional_solve'] | None = None
    udf: CompiledSources | None = None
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
    materials: dict[Role, Annotated[Fluid | RegionalMixture | Solid, Field(discriminator='kind')]] = Field(min_length=1)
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
            valid_kind = (
                material is not None
                and ((region.kind == 'solid' and material.kind == 'solid')
                     or (region.kind == 'fluid' and material.kind in ('fluid', 'mixture')))
            )
            if not valid_kind:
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
        if {r.material for r in self.regions.values()} != self.materials.keys():
            raise ValueError('materials: every material must be assigned to a region')
        boussinesq_op_temps: set[float] = set()
        mixtures = [m for m in self.materials.values() if isinstance(m, RegionalMixture)]
        reacting = physics.reactions in ('eddy-dissipation', 'finite-rate-eddy-dissipation')
        if len(mixtures) > 1:
            raise ValueError('materials: at most one multi-species mixture material is supported per case')
        if reacting and (not mixtures or not physics.energy or not mixtures[0].fluent_database_mixture):
            raise ValueError('volumetric reactions require a mixture with fluent_database_mixture and energy enabled')
        if physics.turbulent_schmidt is not None and (not mixtures or physics.turbulence == 'laminar'):
            raise ValueError('turbulent Schmidt requires turbulent species transport')
        if physics.viscous_heating and mixtures:
            raise ValueError('explicit viscous_heating requires a single ideal gas')
        if mixtures and not reacting and (physics.energy or self.acceptance.species_balance_rel_tol is None):
            raise ValueError('isothermal mixture requires distinct species and a species balance tolerance')
        for role, material in self.materials.items():
            if isinstance(material, Solid):
                if not physics.energy:
                    raise ValueError(f'materials.{role}: solid conduction requires energy')
            elif isinstance(material, RegionalMixture):
                if physics.compressible and material.density_law != 'ideal-gas':
                    raise ValueError(f'materials.{role}: compressible flow requires fluid density_law="ideal-gas"')
                if physics.energy and not reacting and (
                    material.specific_heat_j_kg_k is None or material.thermal_conductivity_w_m_k is None
                ):
                    raise ValueError(f'materials.{role}: thermal fluid requires heat capacity and conductivity')
            else:
                if physics.compressible and material.density_law != 'ideal-gas':
                    raise ValueError(f'materials.{role}: compressible flow requires fluid density_law="ideal-gas"')
                if material.viscosity_law == 'sutherland' and not physics.energy:
                    raise ValueError(f'materials.{role}: sutherland viscosity requires energy=true')
                if physics.energy and (material.specific_heat_j_kg_k is None or material.thermal_conductivity_w_m_k is None):
                    raise ValueError(f'materials.{role}: thermal fluid requires heat capacity and conductivity')
                if isinstance(material.density_kg_m3, BoussinesqDensity):
                    if not physics.energy or physics.gravity_m_s2 is None:
                        raise ValueError(f'materials.{role}.density_kg_m3: boussinesq requires energy and physics.gravity_m_s2')
                    boussinesq_op_temps.add(float(material.density_kg_m3.operating_temperature_k))
        if len(boussinesq_op_temps) > 1:
            raise ValueError('materials: all Boussinesq fluids must share one global operating_temperature_k')
        flow = any(r.kind == 'fluid' for r in self.regions.values())
        closed = flow and all(bc.kind in ('wall', 'symmetry', 'axis') for bc in self.boundaries.values())
        if closed and self.acceptance.mass_balance_rel_tol is not None:
            raise ValueError('Closed loops use closed_section_abs_tol_kg_s, not inlet-based balance')
        if not closed and (
            self.acceptance.closed_section_abs_tol_kg_s is not None
            or self.acceptance.closed_section_rel_tol is not None
        ):
            raise ValueError('closed_section tolerances require a closed fluid loop')
        if flow:
            if (physics.solver not in ('pressure-based', 'density-based-implicit', 'density-based-explicit')
                    or physics.turbulence is None or physics.operating_pressure_pa is None):
                raise ValueError('physics: fluid regions require a flow solver, turbulence and operating pressure')
            if physics.gravity_m_s2 is not None:
                if len(physics.gravity_m_s2) != self.source.dimension:
                    raise ValueError('physics.gravity_m_s2: length must match source.dimension')
                if not all(math.isfinite(g) for g in physics.gravity_m_s2) or not any(abs(g) > 0 for g in physics.gravity_m_s2):
                    raise ValueError('physics.gravity_m_s2: require finite non-zero gravity vector')
        elif physics.solver != 'conduction' or physics.turbulence is not None or physics.operating_pressure_pa is not None:
            raise ValueError('physics: solids alone require conduction without flow settings')
        elif physics.gravity_m_s2 is not None:
            raise ValueError('physics.gravity_m_s2: gravity applies only to fluid regions')
        if (self.acceptance.mass_balance_rel_tol is not None) != (flow and not closed):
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
        if (relative or self.acceptance.energy_balance_abs_tol_w is not None) != (physics.energy and not reacting):
            if not (reacting and (relative or self.acceptance.energy_balance_abs_tol_w is not None)):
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
        axisymmetric = self.source.dimension == 2 and self.physics.two_dim_space == 'axisymmetric'
        is_sa = self.physics.turbulence == 'spalart-allmaras'
        for role, bc in self.boundaries.items():
            path = f'boundaries.{role}'
            region = self._region(bc.region, path + '.region')
            mat = self.materials[region.material]
            is_mixture = isinstance(mat, RegionalMixture)
            if bc.kind == 'axis' and not axisymmetric:
                raise ValueError(f'{path}: axis boundary requires 2D axisymmetric physics')
            port = bc.kind not in ('wall', 'symmetry', 'axis')
            if port and region.kind != 'fluid':
                raise ValueError(f'{path}: flow port on solid region')
            if bc.kind == 'pressure-far-field':
                if (not self.physics.compressible or not self.physics.energy
                        or getattr(mat, 'density_law', None) != 'ideal-gas'):
                    raise ValueError(
                        f'{path}: pressure-far-field requires compressible=true, density_law="ideal-gas" and energy=true'
                    )
                if bc.gauge_pressure is None:
                    raise ValueError(f'{path}.gauge_pressure: required')
                if bc.flow_direction is None and bc.angle_of_attack_deg is None:
                    raise ValueError(f'{path}: pressure-far-field requires flow_direction or angle_of_attack_deg')
            if bc.flow_direction is not None and len(bc.flow_direction) != self.source.dimension:
                raise ValueError(f'{path}.flow_direction: length must match source.dimension')
            if (bc.mass_fractions is not None) != (is_mixture and port):
                raise ValueError(f'{path}.mass_fractions: specify mass fractions on mixture inlets and outlet backflow only')
            if bc.mass_fractions is not None:
                y = bc.mass_fractions
                if (set(y) != set(mat.species) or not all(0 <= v <= 1 for v in y.values())
                        or not math.isclose(math.fsum(y.values()), 1., rel_tol=0., abs_tol=1e-9)):
                    raise ValueError(f'{path}.mass_fractions: named species fractions must close to unity')
            has_turb_len = bc.viscosity_ratio is not None or bc.hydraulic_diameter_m is not None
            if is_sa and turbulent and port:
                if bc.viscosity_ratio is None or (not has_turb_len and bc.turbulence_intensity is not None):
                    raise ValueError(f'{path}: spalart-allmaras requires viscosity_ratio')
            elif (bc.turbulence_intensity is not None) != (turbulent and port) or has_turb_len != (turbulent and port):
                raise ValueError(f'{path}: turbulence pair required only for turbulent flow ports')
            if (bc.heat_transfer_coefficient_w_m2_k is None) != (bc.ambient_temperature_k is None):
                raise ValueError(f'{path}: convection requires both coefficient and ambient temperature')
            modes = sum(v is not None for v in (bc.temperature_k, bc.heat_flux_w_m2, bc.ambient_temperature_k))
            thermal = self.physics.energy and bc.kind not in ('symmetry', 'axis')
            if modes != int(thermal) or (port and thermal and bc.temperature_k is None):
                raise ValueError(f'{path}: use one thermal wall condition or port temperature only with energy')
            required = {'velocity-inlet': 'velocity_m_s', 'mass-flow-inlet': 'mass_flow_kg_s',
                        'pressure-inlet': 'total_pressure', 'pressure-outlet': 'gauge_pressure',
                        'pressure-far-field': 'mach_number'}.get(bc.kind)
            if required and getattr(bc, required) is None:
                raise ValueError(f'{path}.{required}: required')
            conditions[role] = bc.si(path, named_expressions=self.named_expressions)
            if bc.kind == 'pressure-far-field' and bc.angle_of_attack_deg is not None:
                rad = math.radians(float(bc.angle_of_attack_deg))
                if self.source.dimension == 2:
                    conditions[role]['flow_direction'] = [math.cos(rad), math.sin(rad)]
                else:
                    conditions[role]['flow_direction'] = [math.cos(rad), 0.0, math.sin(rad)]
            if bc.wall_velocity_m_s is not None:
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
            check_absolute_pressures(self.physics, conditions[role], path, always_check_gauge=True)
        return conditions

    def _check_solid_temperature_reference(self) -> None:
        if self.physics.time_mode == 'transient':
            return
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
            port = metric.scope == 'boundary' and target.kind not in ('wall', 'symmetry', 'axis')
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
                if volume or metric.reduction != 'integral' or target.kind in ('symmetry', 'axis'):
                    raise ValueError(f'{path}: rates require a non-symmetry surface integral')
            elif metric.reduction not in ('min', 'max', 'volume_average' if volume else 'area_average'):
                if metric.reduction != 'mass_weighted_average' or not through:
                    raise ValueError(f'{path}.reduction: incompatible weighting for target')
            if metric.reference_role is not None:
                ref = self.boundaries.get(metric.reference_role)
                if (not port or metric.field != 'pressure_pa' or metric.role == metric.reference_role
                        or not ref or ref.kind in ('wall', 'symmetry', 'axis')):
                    raise ValueError(f'{path}.reference_role: pressure difference requires two distinct flow ports')

    def _schedule(self) -> dict:
        restart = self.source.kind == 'case_data'
        if restart and (self.execution != 'regional_solve' or self.udf or self.source.allowed_transitions):
            raise ValueError('regional restart requires unchanged regional_solve settings without UDF')
        if self.execution != 'regional_solve':
            if self.solution is not None or self.engineering is not None:
                raise ValueError('solution requires regional_solve')
            return {}
        sol = self.solution
        if sol is None or (sol.initialization == 'resume') != restart or sol.initial_relaxation:
            raise ValueError('regional_solve requires resume exactly for a paired case_data source')
        if not self.physics.energy or not self.metrics:
            raise ValueError('regional_solve requires energy and explicit engineering metrics')
        conduction = self.physics.solver == 'conduction'
        if conduction and (sol.coupling or sol.initialization != 'standard'):
            raise ValueError('solid conduction requires standard initialization and no pressure coupling')
        if sol.flux_type is not None and not self.physics.solver.startswith('density-based'):
            raise ValueError('solution.flux_type requires a density-based solver')
        if self.physics.solver.startswith('density-based') and sol.coupling is not None:
            raise ValueError('density-based solver does not use pressure-velocity coupling')
        species = next((m.species for m in self.materials.values() if isinstance(m, RegionalMixture)), [])
        names = ['energy'] if conduction else equations(
            self.source.dimension, self.physics.turbulence, self.physics.energy, species
        )
        schemes = {}
        for idx_s, stage in enumerate(sol.stages):
            eff_mode = stage.time_mode or self.physics.time_mode
            is_tr_stage = stage.time_step_s is not None
            if idx_s == 0 and stage.inherit_solution is True and not restart:
                raise ValueError('solution.stages[0]: inherit_solution=true requires a case_data source')
            if eff_mode == 'transient':
                if not is_tr_stage:
                    raise ValueError(f'solution.stages[{idx_s}]: transient physics requires time_step_s, num_time_steps and max_iter_per_step')
                if stage.monitor is not None:
                    raise ValueError(f'solution.stages[{idx_s}]: transient_steady_monitor_unsupported: set monitor=null for transient stages')
                if stage.transient_monitor and stage.transient_monitor.fft_measurement:
                    if stage.transient_monitor.fft_measurement not in self.measurements:
                        raise ValueError(
                            f'solution.stages[{idx_s}].transient_monitor.fft_measurement: '
                            f'unknown measurement {stage.transient_monitor.fft_measurement!r}'
                        )
            else:
                if (is_tr_stage or stage.batch_time_steps is not None
                        or stage.transient_monitor is not None or stage.transient_formulation is not None):
                    raise ValueError('regional steady stage forbids transient time-step fields')
                monitor = stage.monitor
                if not monitor or monitor.observables or monitor.measurements or monitor.recovery:
                    raise ValueError('regional stages require monitoring via metrics without recovery')
                required = {'flow': not conduction, 'temperature': True}
                if not stage.equations.items() <= required.items():
                    raise ValueError('regional stages cannot disable monitored equations or enable nonphysical equations')
                stage.check_relaxation(sol, self.physics)
            schemes.update(stage.discretization)
        if 'first-order-upwind' in schemes.values():
            raise ValueError('regional final stage must restore second order')
        schedule = freeze_schedule(sol, names, None if conduction else self.physics.turbulence)
        for idx_s, (stage, frozen_s) in enumerate(zip(sol.stages, schedule['stages'], strict=True)):
            if stage.boundary_updates:
                norm_updates: dict[str, dict[str, Any]] = {}
                for role, upd in stage.boundary_updates.items():
                    bc = self.boundaries.get(role)
                    if bc is None:
                        raise ValueError(f'solution.stages[{idx_s}].boundary_updates.{role}: unknown boundary role')
                    norm_updates[role] = boundary_scalars(
                        upd, f'solution.stages[{idx_s}].boundary_updates.{role}', self.named_expressions,
                        update_kind=bc.kind, energy=self.physics.energy)
                    check_absolute_pressures(
                        self.physics, norm_updates[role],
                        f'solution.stages[{idx_s}].boundary_updates.{role}', always_check_gauge=True)
                frozen_s['boundary_updates'] = norm_updates
        targets = {name: metric.model_dump(exclude_none=True) for name, metric in self.metrics.items()}
        if self.engineering:
            self.engineering.compile(targets)
            targets.update({k: v.model_dump(exclude_none=True) for k, v in self.engineering.derived.items()})
        reports = {k: v.model_dump(exclude_none=True) for k, v in self.measurements.items()}
        joint_monitor({'observables': targets}, reports)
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
        if self.physics.two_dim_space is not None and self.source.dimension != 2:
            raise ValueError('physics.two_dim_space applies only to 2D')
        axisymmetric = self.source.dimension == 2 and self.physics.two_dim_space == 'axisymmetric'
        if self.source.dimension == 2:
            if axisymmetric and self.source.planar_depth is not None:
                raise ValueError('axisymmetric 2D does not use planar_depth')
            if not axisymmetric and self.source.planar_depth is None:
                raise ValueError('planar_depth required only for planar 2D')
        if self.mesh is not None:
            if (self.source.kind != 'cad' or self.mesh.method != 'fluent-watertight-polyhexcore'
                    or self.mesh.workflow_type is None or not self.mesh.workflow_tasks
                    or self.source.dimension != 3):
                raise ValueError('regional mesh requires 3D cad source with fluent-watertight-polyhexcore declarative workflow')
        elif self.source.kind == 'cad':
            raise ValueError('CAD source requires a mesh recipe')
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
        physics_dict = self.physics.model_dump(exclude_none=True)
        if not self.physics.compressible:
            physics_dict.pop('compressible', None)
        if self.physics.time_mode == 'transient':
            physics_dict.setdefault('transient_formulation', 'second-order-implicit')
        reacting = self.physics.reactions in ('eddy-dissipation', 'finite-rate-eddy-dissipation')
        regime = dict(energy=self.physics.energy, turbulent=turbulent, compressible=bool(self.physics.compressible))
        if reacting:
            regime['reacting'] = True
        if axisymmetric:
            regime['axisymmetric'] = True
        materials_dump = {}
        for k, v in self.materials.items():
            row = v.model_dump(exclude_none=True)
            if isinstance(v, Fluid):
                if row.get('density_law') == 'constant':
                    row.pop('density_law', None)
                if row.get('viscosity_law') == 'constant':
                    row.pop('viscosity_law', None)
            materials_dump[k] = row
        normalized = dict(
                    schema_version=3, source=self.source.si(), physics=physics_dict,
                    **({'execution': self.execution} if self.execution else {}),
                    **({'udf': self.udf.model_dump()} if self.udf else {}),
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
                    regime=regime,
                    operating_point=dict(characteristic_length_m=self.characteristic_length.length_m('characteristic_length')),
                    tolerances=limits, resource_limits=self.resources.model_dump(exclude_none=True),
                    materials=materials_dump,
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
        if self.execution == 'regional_solve' and any(bc['kind'] == 'pressure-far-field' for bc in conditions.values()):
            far_field_reference(normalized)
        return normalized

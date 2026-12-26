"""Versioned project normalization, shared quantities and v2 single-fluid runs."""
from __future__ import annotations

import math
import re
from decimal import Decimal
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ..convergence.criteria import equations, residual_plan, suggested_observables
from .entities import EntityGroupSpec, resolve_entity_groups
from .expressions import ExpressionRef, NamedExpression, SinusoidalLaw, resolve_expression_source
from .measurements import MeasurementSpec, ReferenceValuesSpec, validate_and_resolve_measurements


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
    kind: Literal['mesh', 'case', 'case_data', 'step', 'cad']
    data_rel_path: str | None = Field(default=None, pattern=r'^inputs/[^/]+/[^/]+\.dat\.h5$')
    data_sha256: str | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    cell_count: int | None = Field(default=None, gt=0)
    rel_path: str = Field(pattern=r'^inputs/[^/]+/[^/]+$')
    sha256: str = Field(pattern='^[a-f0-9]{64}$')
    dimension: Literal[2, 3]
    coord_unit: Literal['m', 'mm']
    scale_factor: float | None = Field(default=None, gt=0)
    planar_depth: Quantity | None = None
    reference_depth: Quantity | None = None
    allowed_transitions: list[Literal['steady_to_transient', 'bc_expression_update']] = Field(default_factory=list)

    @model_validator(mode='after')
    def check_dimension(self) -> Self:
        if self.dimension != 2 and self.planar_depth is not None:
            raise ValueError('planar_depth applies only to 2D')
        if self.reference_depth is not None and self.dimension != 2:
            raise ValueError('source.reference_depth applies only to planar 2D')
        if self.allowed_transitions and self.kind != 'case_data':
            raise ValueError('allowed_transitions applies only to case_data restarts')
        if len(set(self.allowed_transitions)) != len(self.allowed_transitions):
            raise ValueError('allowed_transitions must not contain duplicates')
        suffix = {
            'step': ('.stp', '.step'),
            'cad': ('.fmd', '.scdoc', '.dsco', '.pmdb', '.stp', '.step'),
            'mesh': ('.msh.h5', '.msh', '.msh.gz'),
        }.get(self.kind, '.cas.h5')
        if not self.rel_path.lower().endswith(suffix):
            raise ValueError('source.kind and registered file extension disagree')
        if self.kind == 'case_data':
            if self.data_rel_path != self.rel_path[:-7] + '.dat.h5' or not self.data_sha256:
                raise ValueError('case_data requires a co-located matching .dat.h5 and SHA-256')
        elif self.data_rel_path or self.data_sha256:
            raise ValueError('data reference requires case_data')
        return self

    def si(self) -> dict:
        source = self.model_dump(exclude={'planar_depth', 'reference_depth', 'allowed_transitions'})
        if self.allowed_transitions:
            source['allowed_transitions'] = list(self.allowed_transitions)
        if self.planar_depth:
            depth = self.planar_depth.length_m('source.planar_depth')
            reference = self.reference_depth.length_m('source.reference_depth') if self.reference_depth else 1.
            scale = depth / reference
            if not 0 < scale < math.inf:
                raise ValueError('source: invalid planar integral scale')
            source.update(planar_depth_m=depth, reference_depth_m=reference, integral_scale=scale)
        return source


class Physics(_Strict):
    time_mode: Literal['steady', 'transient']
    transient_formulation: Literal['first-order-implicit', 'second-order-implicit'] | None = None
    solver: Literal['pressure-based', 'density-based-implicit', 'density-based-explicit']
    two_dim_space: Literal['planar', 'axisymmetric'] | None = None
    turbulence: Literal['laminar', 'sst-k-omega', 'k-epsilon-realizable', 'spalart-allmaras']
    turbulent_schmidt: float | None = Field(default=None, gt=0)
    enhanced_wall: Literal[True] | None = None
    energy: bool
    compressible: bool = False
    reactions: Literal['off', 'eddy-dissipation', 'finite-rate-eddy-dissipation'] | None = None
    operating_pressure_pa: float | None = Field(default=None, ge=0)

    @model_validator(mode='after')
    def check_physics_modes(self) -> Self:
        if self.transient_formulation is not None and self.time_mode != 'transient':
            raise ValueError('transient_formulation requires time_mode="transient"')
        if self.solver.startswith('density-based') and not self.compressible:
            raise ValueError('density-based solver requires compressible=true')
        if self.compressible and not self.energy:
            raise ValueError('compressible ideal-gas flow requires energy=true')
        if self.compressible and self.operating_pressure_pa is None:
            raise ValueError('compressible flow requires operating_pressure_pa')
        return self


class SutherlandViscosity(_Strict):
    option: Literal['three-coefficient-method'] = 'three-coefficient-method'
    reference_viscosity_pa_s: float = Field(default=1.716e-5, gt=0)
    reference_temperature_k: float = Field(default=273.11, gt=0)
    effective_temperature_k: float = Field(default=110.56, gt=0)


class Material(_Strict):
    name: str = Field(min_length=1)
    density_law: Literal['constant', 'ideal-gas'] = 'constant'
    density_kg_m3: float | None = Field(default=None, gt=0)
    molecular_weight_kg_kmol: float | None = Field(default=None, gt=0)
    viscosity_law: Literal['constant', 'sutherland'] = 'constant'
    viscosity_pa_s: float | None = Field(default=None, gt=0)
    sutherland: SutherlandViscosity | None = None
    specific_heat_j_kg_k: float | None = Field(default=None, gt=0)
    thermal_conductivity_w_m_k: float | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def check_density_law(self) -> Self:
        if self.density_law == 'constant' and self.density_kg_m3 is None:
            raise ValueError('constant density material requires density_kg_m3')
        if self.viscosity_law == 'constant':
            if self.viscosity_pa_s is None:
                raise ValueError('constant viscosity material requires viscosity_pa_s')
            if self.sutherland is not None:
                raise ValueError('sutherland parameters require viscosity_law="sutherland"')
        else:
            if self.sutherland is None:
                self.sutherland = SutherlandViscosity()
        return self


class Mixture(_Strict):
    name: str = Field(min_length=1)
    species: list[str] = Field(min_length=2)
    density_law: Literal['volume-weighted-mixing-law', 'incompressible-ideal-gas', 'ideal-gas']
    fluent_database_mixture: str | None = Field(default=None, min_length=1)
    viscosity_pa_s: float | None = Field(default=None, gt=0)
    diffusivity_m2_s: float | None = Field(default=None, gt=0)
    specific_heat_j_kg_k: float | None = Field(default=None, gt=0)
    thermal_conductivity_w_m_k: float | None = Field(default=None, gt=0)

    @model_validator(mode='after')
    def check_mixture_properties(self) -> Self:
        if not self.fluent_database_mixture and (self.viscosity_pa_s is None or self.diffusivity_m2_s is None):
            raise ValueError('mixture without fluent_database_mixture requires viscosity_pa_s and diffusivity_m2_s')
        return self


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


class TransientMonitorSpec(_Strict):
    """Dedicated transient dual-time-stepping monitoring, CFL guard, and statistical window policy."""

    batch_time_steps: int = Field(default=10, gt=0)
    burn_in_time_s: float = Field(default=0.0, ge=0.0)
    min_window_s: float | None = Field(default=None, gt=0.0)
    min_samples: int = Field(default=4, ge=4)
    mean_rel_tol: float = Field(default=0.01, ge=0.0)
    mean_abs_tol: float = Field(default=1e-6, ge=0.0)
    max_cfl: float | None = Field(default=None, gt=0.0)
    min_cell_size_m: float | None = Field(default=None, gt=0.0)
    characteristic_velocity_m_s: float | None = Field(default=None, gt=0.0)
    fft_measurement: str | None = Field(default=None, min_length=1)

    @model_validator(mode='after')
    def check_cfl_inputs(self) -> Self:
        if self.max_cfl is not None and (self.min_cell_size_m is None or self.characteristic_velocity_m_s is None):
            raise ValueError('transient_monitor.max_cfl requires min_cell_size_m and characteristic_velocity_m_s')
        return self


class StageBoundaryUpdate(_Strict):
    """Controlled boundary scalar/expression update applied right before executing a stage."""

    gauge_pressure: Quantity | ExpressionRef | SinusoidalLaw | None = None
    total_pressure: Quantity | ExpressionRef | SinusoidalLaw | None = None
    velocity_m_s: float | ExpressionRef | SinusoidalLaw | None = None
    heat_flux_w_m2: float | ExpressionRef | SinusoidalLaw | None = None

    @model_validator(mode='after')
    def check_nonempty(self) -> Self:
        if all(
            getattr(self, k) is None
            for k in ('gauge_pressure', 'total_pressure', 'velocity_m_s', 'heat_flux_w_m2')
        ):
            raise ValueError('boundary_updates entry must specify at least one supported field')
        if isinstance(self.velocity_m_s, (int, float)) and (isinstance(self.velocity_m_s, bool) or self.velocity_m_s <= 0):
            raise ValueError('boundary_updates.velocity_m_s scalar must be > 0')
        return self


class Stage(_Strict):
    time_mode: Literal['steady', 'transient'] | None = None
    transient_formulation: Literal['first-order-implicit', 'second-order-implicit'] | None = None
    inherit_solution: bool | None = None
    iterations: int | None = Field(default=None, gt=0)
    time_step_s: float | None = Field(default=None, gt=0)
    num_time_steps: int | None = Field(default=None, gt=0)
    max_iter_per_step: int | None = Field(default=None, gt=0)
    batch_time_steps: int | None = Field(default=None, gt=0)
    monitor: Monitor | None = Field(default_factory=Monitor)
    transient_monitor: TransientMonitorSpec | None = None
    boundary_updates: dict[str, StageBoundaryUpdate] | None = None
    discretization: dict[str, Literal['first-order-upwind', 'second-order-upwind', 'second-order']] = Field(default_factory=dict)
    equations: dict[str, bool] = Field(default_factory=dict)

    @model_validator(mode='after')
    def check_stage_schedule(self) -> Self:
        transient_fields = (self.time_step_s, self.num_time_steps, self.max_iter_per_step)
        if any(v is not None for v in transient_fields):
            if not all(v is not None for v in transient_fields):
                raise ValueError('transient stage requires time_step_s, num_time_steps and max_iter_per_step')
            if self.iterations is None:
                self.iterations = int(self.num_time_steps) * int(self.max_iter_per_step)
        elif self.iterations is None:
            raise ValueError('steady stage requires iterations')
        if self.time_mode == 'steady' and any(
            v is not None
            for v in (
                self.time_step_s,
                self.num_time_steps,
                self.max_iter_per_step,
                self.batch_time_steps,
                self.transient_monitor,
                self.transient_formulation,
            )
        ):
            raise ValueError('steady stage forbids transient time-step fields')
        if self.time_mode == 'transient':
            if not all(v is not None for v in transient_fields):
                raise ValueError('transient stage requires time_step_s, num_time_steps and max_iter_per_step')
            if self.monitor is not None:
                raise ValueError('transient_steady_monitor_unsupported: set monitor=null for transient stages')
        if self.transient_monitor is not None and not all(v is not None for v in transient_fields):
            raise ValueError('transient_monitor requires a transient stage with time_step_s, num_time_steps and max_iter_per_step')
        return self


class Solution(_Strict):
    initialization: Literal['standard', 'hybrid', 'resume', 'fmg']
    stages: list[Stage] = Field(min_length=1)
    residual_criteria: dict[str, float] = Field(default_factory=dict)
    residual_scaling: Literal['global', 'local', 'unscaled'] = 'global'
    normalize_residuals: bool = False
    coupling: Literal['SIMPLE', 'SIMPLEC', 'Coupled'] | None = None
    flux_type: Literal['Roe-FDS', 'AUSM'] | None = None
    courant_number: float | None = Field(default=None, gt=0)
    pseudo_time_method: Literal['off', 'global-time-step', 'local-time-step'] | None = None
    initial_relaxation: dict[Literal['urf_pressure', 'urf_momentum'], float] | None = None

    @model_validator(mode='after')
    def check_initial_relaxation(self):
        changes = self.initial_relaxation
        if changes is not None and (self.coupling not in ('SIMPLE', 'SIMPLEC') or len(changes) != 1
                                    or not 0 < next(iter(changes.values())) <= 1):
            raise ValueError('one segregated-flow relaxation factor in (0,1] required')
        return self


class Boundary(_Strict):
    kind: Literal[
        'velocity-inlet',
        'mass-flow-inlet',
        'pressure-inlet',
        'pressure-outlet',
        'pressure-far-field',
        'wall',
        'symmetry',
        'axis',
    ]
    zone: str = Field(min_length=1)
    zone_id: int | None = Field(default=None, gt=0)
    convert_from_kind: Literal['symmetry'] | None = None
    gauge_pressure: Quantity | ExpressionRef | SinusoidalLaw | None = None
    total_pressure: Quantity | ExpressionRef | SinusoidalLaw | None = None
    supersonic_initial_gauge_pressure: Quantity | None = None
    velocity_m_s: float | ExpressionRef | SinusoidalLaw | None = None
    mach_number: float | None = Field(default=None, gt=0)
    flow_direction: list[float] | None = Field(default=None, min_length=2, max_length=3)
    angle_of_attack_deg: float | None = None
    inlet_method: Literal['normal-velocity', 'normal-mass-flow-rate'] | None = None
    reference_frame: Literal['absolute'] | None = None
    mass_flow_kg_s: float | None = Field(default=None, gt=0)
    heat_flux_w_m2: float | ExpressionRef | SinusoidalLaw | None = None
    temperature_k: float | None = Field(default=None, gt=0)
    turbulence_intensity: float | None = Field(default=None, gt=0, le=1)
    viscosity_ratio: float | None = Field(default=None, gt=0)
    hydraulic_diameter_m: float | None = Field(default=None, gt=0)
    mass_fractions: dict[str, float] | None = None
    wall_motion: Literal['stationary', 'moving'] | None = None
    wall_velocity_m_s: list[float] | None = Field(default=None, min_length=2, max_length=3)
    shear_condition: Literal['no-slip', 'specified-shear'] | None = None
    shear_stress_pa: list[float] | None = Field(default=None, min_length=2, max_length=3)

    @model_validator(mode='after')
    def check_condition(self) -> Self:
        if isinstance(self.velocity_m_s, (int, float)) and (isinstance(self.velocity_m_s, bool) or self.velocity_m_s <= 0):
            raise ValueError('velocity_m_s must be positive')
        if self.convert_from_kind is not None and self.kind != 'axis':
            raise ValueError('convert_from_kind applies only to axis boundaries')
        if self.viscosity_ratio is not None and self.hydraulic_diameter_m is not None:
            raise ValueError('specify either viscosity_ratio or hydraulic_diameter_m, not both')
        if self.kind == 'wall' and self.heat_flux_w_m2 is not None and self.temperature_k is not None:
            raise ValueError('wall thermal condition cannot set both heat_flux_w_m2 and temperature_k')
        if self.kind != 'wall' and any(
            v is not None for v in (self.wall_motion, self.wall_velocity_m_s, self.shear_condition, self.shear_stress_pa)
        ):
            raise ValueError('wall_motion, wall_velocity_m_s, shear_condition and shear_stress_pa require kind="wall"')
        if self.wall_velocity_m_s is not None and not all(math.isfinite(float(v)) for v in self.wall_velocity_m_s):
            raise ValueError('wall_velocity_m_s must contain finite numbers')
        if self.wall_motion == 'moving' and (
            self.wall_velocity_m_s is None or not any(abs(float(v)) > 0 for v in self.wall_velocity_m_s)
        ):
            raise ValueError('wall_motion="moving" requires non-zero wall_velocity_m_s')
        if self.shear_stress_pa is not None:
            if self.shear_condition != 'specified-shear':
                raise ValueError('shear_stress_pa requires shear_condition="specified-shear"')
            if not all(math.isfinite(float(v)) for v in self.shear_stress_pa):
                raise ValueError('shear_stress_pa must contain finite numbers')
        if self.shear_condition == 'specified-shear' and (
            self.wall_motion == 'moving'
            or (self.wall_velocity_m_s is not None and any(abs(float(v)) > 0 for v in self.wall_velocity_m_s))
        ):
            raise ValueError('specified-shear wall cannot combine with moving wall velocity')
        method = {'velocity-inlet': 'normal-velocity', 'mass-flow-inlet': 'normal-mass-flow-rate'}.get(self.kind)
        if self.inlet_method is not None and self.inlet_method != method:
            raise ValueError('inlet_method does not match boundary kind')
        if method:
            self.inlet_method = method
            self.reference_frame = 'absolute'
        elif self.reference_frame is not None:
            raise ValueError('reference_frame is only supported for inlets')
        for key, kind in (('velocity_m_s', 'velocity-inlet'), ('mass_flow_kg_s', 'mass-flow-inlet'),
                          ('total_pressure', 'pressure-inlet'), ('supersonic_initial_gauge_pressure', 'pressure-inlet'),
                          ('mach_number', 'pressure-far-field'), ('flow_direction', 'pressure-far-field'),
                          ('angle_of_attack_deg', 'pressure-far-field'), ('heat_flux_w_m2', 'wall')):
            if getattr(self, key) is not None and self.kind != kind:
                raise ValueError(f'{key} requires {kind}')
        if self.gauge_pressure is not None and self.kind not in ('pressure-outlet', 'pressure-far-field'):
            raise ValueError('gauge_pressure requires pressure-outlet or pressure-far-field')
        if self.flow_direction is not None and self.angle_of_attack_deg is not None:
            raise ValueError('specify either flow_direction or angle_of_attack_deg, not both')
        if self.flow_direction is not None:
            if not all(math.isfinite(float(v)) for v in self.flow_direction):
                raise ValueError('flow_direction must contain finite numbers')
            norm = math.sqrt(sum(float(v) * float(v) for v in self.flow_direction))
            if not math.isfinite(norm) or norm <= 0.0:
                raise ValueError('flow_direction must be a non-zero vector')
            self.flow_direction = [float(v) / norm for v in self.flow_direction]
        if self.angle_of_attack_deg is not None and not math.isfinite(float(self.angle_of_attack_deg)):
            raise ValueError('angle_of_attack_deg must be finite')
        return self

    def si(self, path: str, *, named_expressions: dict[str, NamedExpression] | None = None) -> dict:
        condition = self.model_dump(
            exclude={
                'zone',
                'zone_id',
                'gauge_pressure',
                'total_pressure',
                'supersonic_initial_gauge_pressure',
                'velocity_m_s',
                'heat_flux_w_m2',
            },
            exclude_none=True,
        )
        expr_meta: dict[str, dict[str, Any]] = {}
        if self.gauge_pressure is not None:
            if isinstance(self.gauge_pressure, Quantity):
                condition['gauge_pressure_pa'] = self.gauge_pressure.si(f'{path}.gauge_pressure', 'Pa', 'kPa', '1000')
            else:
                compiled, meta = resolve_expression_source(
                    self.gauge_pressure,
                    expected_si_unit='Pa',
                    field_path=f'{path}.gauge_pressure',
                    named_expressions=named_expressions,
                )
                condition['gauge_pressure_pa'] = compiled
                expr_meta['gauge_pressure_pa'] = meta
        if self.total_pressure is not None:
            if isinstance(self.total_pressure, Quantity):
                condition['total_pressure_pa'] = self.total_pressure.si(f'{path}.total_pressure', 'Pa', 'kPa', '1000')
            else:
                compiled, meta = resolve_expression_source(
                    self.total_pressure,
                    expected_si_unit='Pa',
                    field_path=f'{path}.total_pressure',
                    named_expressions=named_expressions,
                )
                condition['total_pressure_pa'] = compiled
                expr_meta['total_pressure_pa'] = meta
        if self.supersonic_initial_gauge_pressure is not None:
            condition['supersonic_initial_gauge_pressure_pa'] = self.supersonic_initial_gauge_pressure.si(
                f'{path}.supersonic_initial_gauge_pressure', 'Pa', 'kPa', '1000'
            )
        if self.velocity_m_s is not None:
            if isinstance(self.velocity_m_s, (int, float)):
                condition['velocity_m_s'] = float(self.velocity_m_s)
            else:
                compiled, meta = resolve_expression_source(
                    self.velocity_m_s,
                    expected_si_unit='m/s',
                    field_path=f'{path}.velocity_m_s',
                    named_expressions=named_expressions,
                )
                condition['velocity_m_s'] = compiled
                expr_meta['velocity_m_s'] = meta
        if self.heat_flux_w_m2 is not None:
            if isinstance(self.heat_flux_w_m2, (int, float)):
                condition['heat_flux_w_m2'] = float(self.heat_flux_w_m2)
            else:
                compiled, meta = resolve_expression_source(
                    self.heat_flux_w_m2,
                    expected_si_unit='W/m2',
                    field_path=f'{path}.heat_flux_w_m2',
                    named_expressions=named_expressions,
                )
                condition['heat_flux_w_m2'] = compiled
                expr_meta['heat_flux_w_m2'] = meta
        if expr_meta:
            condition['expressions'] = expr_meta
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


ALLOWED_WORKFLOW_TASKS: frozenset[str] = frozenset({
    'Import Geometry',
    'Import CAD and Part Management',
    'Add Local Sizing',
    'Generate the Surface Mesh',
    'Describe Geometry',
    'Describe Geometry and Flow',
    'Add Enclosure',
    'Enclose Fluid Regions (Capping)',
    'Create Regions',
    'Extract Edge Features',
    'Identify Regions',
    'Define Leakage Threshold',
    'Update Region Settings',
    'Choose Mesh Control Options',
    'Share Topology',
    'Apply Share Topology',
    'Update Boundaries',
    'Update Regions',
    'Add Boundary Layers',
    'Add Thin Volume Meshing Controls',
    'Generate the Volume Mesh',
    'Improve Surface Mesh',
    'Improve Volume Mesh',
    'Check Mesh',
})

ALLOWED_INSERT_COMMANDS: frozenset[str] = frozenset({
    'ImproveVolumeMesh',
    'ImproveSurfaceMesh',
    'ShareTopology',
    'AddBoundaryLayers',
    'AddLocalSizing',
})

_DRIVE_COLON_RE = re.compile(r'(?:^|[\s"\'])[A-Za-z]:[\\/]')
_PATH_KEY_TOKENS = ('file', 'path', 'dir', 'folder', 'export', 'write', 'save')


def _check_workflow_arg(key: str, value: Any, *, loc: str) -> None:
    low_key = key.lower()
    if any(tok in low_key for tok in ('export', 'write', 'save')):
        raise ValueError(f'{loc}: forbidden write/export workflow argument {key!r}')
    is_path_key = (
        any(tok in low_key for tok in ('file', 'path', 'folder', 'directory'))
        or low_key.endswith('dir')
    )
    if isinstance(value, str):
        if is_path_key:
            if value not in ('', '$SOURCE_PATH', 'yes', 'no'):
                raise ValueError(f'{loc}: external file path forbidden in {key!r}; use "$SOURCE_PATH"')
            return
        if value == '$SOURCE_PATH':
            return
        if '..' in value or '\\\\' in value or _DRIVE_COLON_RE.search(value):
            raise ValueError(f'{loc}: unsafe path-like value forbidden in {key!r}')
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            _check_workflow_arg(key, item, loc=f'{loc}[{idx}]')
    elif isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise ValueError(f'{loc}: workflow argument keys must be strings')
            _check_workflow_arg(k, v, loc=f'{loc}.{k}')


def validate_workflow_tasks(workflow_tasks: list[dict[str, Any]], part_management: dict[str, Any] | None = None) -> None:
    """Enforce strict task allowlist and host-path confinement on declarative Fluent Meshing workflows."""
    if part_management is not None:
        if not isinstance(part_management, dict):
            raise ValueError('part_management must be an object')
        allowed_pm = {'copy_paths', 'one_zone_per', 'ignore_solid_names', 'part_per_body'}
        extra_pm = set(part_management) - allowed_pm
        if extra_pm:
            raise ValueError(f'part_management contains unsupported keys: {sorted(extra_pm)}')
        for p in part_management.get('copy_paths') or []:
            if not isinstance(p, str) or not p.startswith('/') or '..' in p or ':' in p or '\\' in p:
                raise ValueError(f'invalid CAD tree copy_path: {p!r}')
    allowed_step_keys = {
        'task', 'args', 'args_sequence', 'use_update_dict', 'insert_next_task',
        'update_child_tasks_before', 'update_child_tasks', 'add_child', 'child_name',
        'child_args', 'clear_parent_args', 'execute_child', 'execute',
        'insert_compound_child',
    }
    for idx, step in enumerate(workflow_tasks):
        if not isinstance(step, dict):
            raise ValueError(f'workflow_tasks[{idx}] must be an object')
        extra = set(step) - allowed_step_keys
        if extra:
            raise ValueError(f'workflow_tasks[{idx}] unsupported keys: {sorted(extra)}')
        task = step.get('task')
        if not isinstance(task, str) or task not in ALLOWED_WORKFLOW_TASKS:
            raise ValueError(f'workflow_tasks[{idx}]: task {task!r} is not in ALLOWED_WORKFLOW_TASKS')
        ins = step.get('insert_next_task')
        if ins is not None and (not isinstance(ins, str) or ins not in ALLOWED_INSERT_COMMANDS):
            raise ValueError(f'workflow_tasks[{idx}]: insert_next_task {ins!r} is not in ALLOWED_INSERT_COMMANDS')
        if 'args' in step:
            if not isinstance(step['args'], dict):
                raise ValueError(f'workflow_tasks[{idx}].args must be an object')
            _check_workflow_arg('args', step['args'], loc=f'workflow_tasks[{idx}].args')
        if 'args_sequence' in step:
            if not isinstance(step['args_sequence'], list):
                raise ValueError(f'workflow_tasks[{idx}].args_sequence must be a list')
            for s_idx, item in enumerate(step['args_sequence']):
                if not isinstance(item, dict):
                    raise ValueError(f'workflow_tasks[{idx}].args_sequence[{s_idx}] must be an object')
                _check_workflow_arg('args', item, loc=f'workflow_tasks[{idx}].args_sequence[{s_idx}]')
        if 'child_args' in step:
            if not isinstance(step['child_args'], dict):
                raise ValueError(f'workflow_tasks[{idx}].child_args must be an object')
            _check_workflow_arg('child_args', step['child_args'], loc=f'workflow_tasks[{idx}].child_args')


_SAFE_ZONE_GLOB_RE = re.compile(r'^[A-Za-z0-9_.*:-]{1,80}$')


class PeriodicRecoveryStep(_Strict):
    """Bounded, declarative Fluent Meshing translational/rotational periodicity recovery."""
    type: Literal['translational', 'rotational'] = 'translational'
    method: Literal['semi-auto', 'auto'] = 'semi-auto'
    zones: list[str] = Field(min_length=1, max_length=32)
    offset: list[float] | None = Field(default=None, min_length=3, max_length=3)
    after_task: str = 'Create Regions'

    @model_validator(mode='after')
    def check_periodic(self) -> Self:
        if self.after_task not in ALLOWED_WORKFLOW_TASKS:
            raise ValueError(f'periodic after_task {self.after_task!r} is not in ALLOWED_WORKFLOW_TASKS')
        for z in self.zones:
            if not _SAFE_ZONE_GLOB_RE.fullmatch(z) or '..' in z:
                raise ValueError(f'unsafe periodic zone pattern: {z!r}')
        if self.type == 'translational':
            if self.offset is None or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in self.offset):
                raise ValueError('translational periodic recovery requires finite 3D offset vector')
            if not any(abs(float(v)) > 0.0 for v in self.offset):
                raise ValueError('translational periodic offset must be non-zero')
        return self


class MeshRecipe(_Strict):
    method: Literal['fluent-watertight-polyhexcore','gmsh-hxt-bl-poly','external-mesh-import']
    profile: Literal['internal-steady-rans','external-aero-bl','cht-solid-fluid','laminar-channel','ftm-dirty-geometry']
    workflow_type: Literal['Watertight Geometry', 'Fault-tolerant Meshing'] | None = None
    part_management: dict[str, Any] | None = None
    workflow_tasks: list[dict[str, Any]] = Field(default_factory=list, max_length=64)
    periodic_boundaries: list[PeriodicRecoveryStep] | None = Field(default=None, max_length=16)
    auto_mesh_interfaces: bool | None = None
    slit_solid_interiors: bool | None = None
    scale_to_m: float | None = Field(default=None, gt=0)
    drop_zone_prefixes: list[str] = Field(default_factory=list, max_length=16)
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

    @model_validator(mode='after')
    def check_declarative_workflow(self) -> Self:
        if self.workflow_tasks or self.part_management is not None:
            validate_workflow_tasks(self.workflow_tasks, self.part_management)
        return self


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
    named_expressions: dict[str, NamedExpression] = Field(default_factory=dict, max_length=64)
    entity_groups: dict[str, EntityGroupSpec] = Field(default_factory=dict)
    reference_values: ReferenceValuesSpec | None = None
    measurements: dict[str, MeasurementSpec] = Field(default_factory=dict)
    characteristic_length: Quantity
    acceptance: Acceptance
    resources: Resources
    confirmed: bool
    origin: str = Field(min_length=1)

    def normalize(self) -> dict:
        source = self.source.si()
        axisymmetric = self.source.dimension == 2 and self.physics.two_dim_space == 'axisymmetric'
        if self.physics.two_dim_space is not None and self.source.dimension != 2:
            raise ValueError('physics.two_dim_space applies only to 2D')
        if self.source.dimension == 2:
            if axisymmetric and self.source.planar_depth is not None:
                raise ValueError('axisymmetric 2D does not use planar_depth')
            if not axisymmetric and self.source.planar_depth is None:
                raise ValueError('planar_depth required only for planar 2D')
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
            declarative_cad = self.source.kind == 'cad'
            if declarative_cad:
                if (plan.method != 'fluent-watertight-polyhexcore' or plan.workflow_type is None
                        or not plan.workflow_tasks or self.source.dimension != 3
                        or not self.resources.max_wall_seconds or not self.resources.min_free_disk_gb):
                    raise ValueError('CAD workflow requires fluent-watertight-polyhexcore, workflow_type, workflow_tasks, 3D, time and disk budgets')
            else:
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
        elif self.source.kind in ('step', 'cad'):
            raise ValueError('STEP or CAD source requires a mesh recipe')
        fluid = next(iter(self.materials.values()))
        mixture = isinstance(fluid, Mixture)
        reacting = self.physics.reactions in ('eddy-dissipation', 'finite-rate-eddy-dissipation')
        if reacting and (not mixture or not self.physics.energy or not fluid.fluent_database_mixture):
            raise ValueError('volumetric reactions require a Mixture with fluent_database_mixture and energy enabled')
        if self.physics.turbulent_schmidt is not None and (not mixture or self.physics.turbulence == 'laminar'):
            raise ValueError('turbulent Schmidt requires turbulent species transport')
        if self.physics.enhanced_wall and self.physics.turbulence != 'k-epsilon-realizable':
            raise ValueError('enhanced wall treatment requires realizable k-epsilon')
        if mixture and (len(set(fluid.species)) != len(fluid.species) or not all(fluid.species)):
            raise ValueError('mixture requires distinct non-empty species names')
        if mixture and not reacting and (self.physics.energy or self.acceptance.species_balance_rel_tol is None):
            raise ValueError('isothermal mixture requires distinct species and a species balance tolerance')
        if self.physics.compressible and fluid.density_law != 'ideal-gas':
            raise ValueError('compressible flow requires fluid density_law="ideal-gas"')
        if not mixture and fluid.viscosity_law == 'sutherland' and not self.physics.energy:
            raise ValueError('sutherland viscosity requires energy=true')
        if self.solution and self.solution.flux_type is not None and not self.physics.solver.startswith('density-based'):
            raise ValueError('solution.flux_type requires a density-based solver')
        if self.solution and self.physics.solver.startswith('density-based') and self.solution.coupling is not None:
            raise ValueError('density-based solver does not use pressure-velocity coupling')
        physics_dict = self.physics.model_dump(exclude_none=True)
        if not self.physics.compressible:
            physics_dict.pop('compressible', None)
        if self.physics.time_mode == 'transient':
            physics_dict.setdefault('transient_formulation', 'second-order-implicit')
        solution = None
        if self.solution:
            steady_stages: list[Stage] = []
            for idx_s, stage in enumerate(self.solution.stages):
                eff_mode = stage.time_mode or self.physics.time_mode
                is_tr_stage = stage.time_step_s is not None
                if eff_mode == 'transient':
                    if not is_tr_stage:
                        raise ValueError(f'solution.stages[{idx_s}]: transient physics requires time_step_s, num_time_steps and max_iter_per_step')
                    if stage.monitor is not None:
                        raise ValueError(f'solution.stages[{idx_s}]: transient_steady_monitor_unsupported: set monitor=null for transient stages')
                else:
                    if is_tr_stage or stage.batch_time_steps is not None or stage.transient_monitor is not None or stage.transient_formulation is not None:
                        raise ValueError(f'solution.stages[{idx_s}]: steady physics forbids transient time-step fields')
                    steady_stages.append(stage)
                if idx_s == 0 and stage.inherit_solution is True and self.source.kind != 'case_data':
                    raise ValueError('solution.stages[0]: inherit_solution=true requires a case_data source')
                if stage.transient_monitor and stage.transient_monitor.fft_measurement:
                    if stage.transient_monitor.fft_measurement not in self.measurements:
                        raise ValueError(
                            f'solution.stages[{idx_s}].transient_monitor.fft_measurement: '
                            f'unknown measurement {stage.transient_monitor.fft_measurement!r}'
                        )
            if any(s.monitor for s in steady_stages) and not all(s.monitor for s in steady_stages):
                raise ValueError('all stages of a monitored solution require a monitor')
            species = fluid.species if mixture else []
            names = equations(self.source.dimension, self.physics.turbulence, self.physics.energy, species)
            solution = self.solution.model_dump(exclude_none=True)
            for idx_s, (stage, frozen_s) in enumerate(zip(self.solution.stages, solution['stages'], strict=True)):
                if stage.boundary_updates:
                    norm_updates: dict[str, dict[str, Any]] = {}
                    for role, upd in stage.boundary_updates.items():
                        bc = self.boundaries.get(role)
                        if bc is None:
                            raise ValueError(f'solution.stages[{idx_s}].boundary_updates.{role}: unknown boundary role')
                        entry: dict[str, Any] = {}
                        upd_expr_meta: dict[str, dict[str, Any]] = {}
                        if upd.gauge_pressure is not None:
                            if bc.kind not in ('pressure-outlet', 'pressure-far-field'):
                                raise ValueError(f'solution.stages[{idx_s}].boundary_updates.{role}.gauge_pressure requires pressure-outlet or pressure-far-field')
                            if isinstance(upd.gauge_pressure, Quantity):
                                entry['gauge_pressure_pa'] = upd.gauge_pressure.si(
                                    f'solution.stages[{idx_s}].boundary_updates.{role}.gauge_pressure', 'Pa', 'kPa', '1000'
                                )
                            else:
                                compiled, meta = resolve_expression_source(
                                    upd.gauge_pressure,
                                    expected_si_unit='Pa',
                                    field_path=f'solution.stages[{idx_s}].boundary_updates.{role}.gauge_pressure',
                                    named_expressions=self.named_expressions,
                                )
                                entry['gauge_pressure_pa'] = compiled
                                upd_expr_meta['gauge_pressure_pa'] = meta
                        if upd.total_pressure is not None:
                            if bc.kind != 'pressure-inlet':
                                raise ValueError(f'solution.stages[{idx_s}].boundary_updates.{role}.total_pressure requires pressure-inlet')
                            if isinstance(upd.total_pressure, Quantity):
                                entry['total_pressure_pa'] = upd.total_pressure.si(
                                    f'solution.stages[{idx_s}].boundary_updates.{role}.total_pressure', 'Pa', 'kPa', '1000'
                                )
                            else:
                                compiled, meta = resolve_expression_source(
                                    upd.total_pressure,
                                    expected_si_unit='Pa',
                                    field_path=f'solution.stages[{idx_s}].boundary_updates.{role}.total_pressure',
                                    named_expressions=self.named_expressions,
                                )
                                entry['total_pressure_pa'] = compiled
                                upd_expr_meta['total_pressure_pa'] = meta
                        if upd.velocity_m_s is not None:
                            if bc.kind != 'velocity-inlet':
                                raise ValueError(f'solution.stages[{idx_s}].boundary_updates.{role}.velocity_m_s requires velocity-inlet')
                            if isinstance(upd.velocity_m_s, (int, float)):
                                entry['velocity_m_s'] = float(upd.velocity_m_s)
                            else:
                                compiled, meta = resolve_expression_source(
                                    upd.velocity_m_s,
                                    expected_si_unit='m/s',
                                    field_path=f'solution.stages[{idx_s}].boundary_updates.{role}.velocity_m_s',
                                    named_expressions=self.named_expressions,
                                )
                                entry['velocity_m_s'] = compiled
                                upd_expr_meta['velocity_m_s'] = meta
                        if upd.heat_flux_w_m2 is not None:
                            if bc.kind != 'wall' or not self.physics.energy:
                                raise ValueError(f'solution.stages[{idx_s}].boundary_updates.{role}.heat_flux_w_m2 requires thermal wall')
                            if isinstance(upd.heat_flux_w_m2, (int, float)):
                                entry['heat_flux_w_m2'] = float(upd.heat_flux_w_m2)
                            else:
                                compiled, meta = resolve_expression_source(
                                    upd.heat_flux_w_m2,
                                    expected_si_unit='W/m2',
                                    field_path=f'solution.stages[{idx_s}].boundary_updates.{role}.heat_flux_w_m2',
                                    named_expressions=self.named_expressions,
                                )
                                entry['heat_flux_w_m2'] = compiled
                                upd_expr_meta['heat_flux_w_m2'] = meta
                        if upd_expr_meta:
                            entry['expressions'] = upd_expr_meta
                        norm_updates[role] = entry
                    frozen_s['boundary_updates'] = norm_updates
            if self.physics.turbulence == 'k-epsilon-realizable':
                final_disc = solution['stages'][-1].setdefault('discretization', {})
                if final_disc.get('k') == 'first-order-upwind' or final_disc.get('epsilon') == 'first-order-upwind':
                    raise ValueError('final stage must restore second-order discretization for k and epsilon')
                final_disc.setdefault('k', 'second-order-upwind')
                final_disc.setdefault('epsilon', 'second-order-upwind')
            elif self.physics.turbulence == 'spalart-allmaras':
                final_disc = solution['stages'][-1].setdefault('discretization', {})
                if final_disc.get('nut') == 'first-order-upwind':
                    raise ValueError('final stage must restore second-order discretization for nut')
                final_disc.setdefault('nut', 'second-order-upwind')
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
                        suggested_observables(self.boundaries, self.physics.energy, species, reacting=reacting).items()}
                    monitor['observables'] = {name: obs.model_dump(exclude_none=True) for name, obs in targets.items()}
                    for name, obs in targets.items():
                        bc = self.boundaries.get(obs.role)
                        if not name or not bc or bc.kind in ('symmetry', 'axis') or (bc.kind == 'wall' and obs.field != 'heat_rate_w'):
                            raise ValueError('observable requires a named, applicable boundary role')
                        if obs.reference_role is not None:
                            ref = self.boundaries.get(obs.reference_role)
                            if (obs.field != 'pressure_pa' or not ref or ref.kind in ('wall', 'symmetry', 'axis')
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
            if self.source.dimension == 2 and not axisymmetric and (source['planar_depth_m'] != 1 or source['reference_depth_m'] != 1):
                raise ValueError('solver execution currently supports unit depth only')
        if self.physics.energy and not reacting and (
                fluid.specific_heat_j_kg_k is None or fluid.thermal_conductivity_w_m_k is None
                or (self.acceptance.energy_balance_rel_tol is None and self.acceptance.energy_balance_abs_tol_w is None)):
            raise ValueError('energy requires heat capacity, conductivity and energy tolerance')
        if self.acceptance.energy_reference_w is not None and self.acceptance.energy_balance_rel_tol is None:
            raise ValueError('energy_reference_w requires a relative tolerance')
        if (self.solution and self.physics.energy and not reacting
                and self.acceptance.energy_balance_rel_tol is not None
                and self.acceptance.energy_reference_w is None
                and not any((b.heat_flux_w_m2 or (b.kind == 'wall' and b.temperature_k is not None)) for b in self.boundaries.values())):
            raise ValueError('adiabatic balance requires energy_reference_w or an absolute-only tolerance in W')
        zones, ids, conditions, bindings = set(), set(), {}, {}
        has_far_field = any(bc.kind == 'pressure-far-field' for bc in self.boundaries.values())
        if has_far_field and (not self.physics.compressible or fluid.density_law != 'ideal-gas' or not self.physics.energy):
            raise ValueError('pressure-far-field requires compressible=true, density_law="ideal-gas" and energy=true')
        for role, bc in self.boundaries.items():
            if bc.kind == 'axis' and not axisymmetric:
                raise ValueError(f'boundaries.{role}: axis boundary requires 2D axisymmetric physics')
            if bc.zone in zones or (bc.zone_id is not None and bc.zone_id in ids):
                raise ValueError(f'boundaries.{role}: duplicate zone or zone ID')
            flow = bc.kind not in {'wall', 'symmetry', 'axis'}
            if (bc.mass_fractions is not None) != (mixture and flow):
                raise ValueError(f'boundaries.{role}: specify mass fractions on mixture inlets and outlet backflow only')
            if bc.mass_fractions is not None:
                y = bc.mass_fractions
                if (set(y) != set(fluid.species) or not all(0 <= v <= 1 for v in y.values())
                        or not math.isclose(math.fsum(y.values()), 1., rel_tol=0., abs_tol=1e-9)):
                    raise ValueError(f'boundaries.{role}: named species fractions must close to unity')
            turbulent = flow and self.physics.turbulence != 'laminar'
            is_sa = self.physics.turbulence == 'spalart-allmaras'
            has_turb_len = bc.viscosity_ratio is not None or bc.hydraulic_diameter_m is not None
            if is_sa and turbulent:
                if not has_turb_len and bc.turbulence_intensity is not None:
                    raise ValueError(f'boundaries.{role}: invalid turbulence parameter pair')
            elif (bc.turbulence_intensity is None) != (not has_turb_len) or (
                    not turbulent and bc.turbulence_intensity is not None):
                raise ValueError(f'boundaries.{role}: invalid turbulence parameter pair')
            if bc.temperature_k is not None and not ((flow or bc.kind == 'wall') and self.physics.energy):
                raise ValueError(f'boundaries.{role}: temperature requires a thermal flow port or wall')
            if bc.flow_direction is not None and len(bc.flow_direction) != self.source.dimension:
                raise ValueError(f'boundaries.{role}.flow_direction: length must match source.dimension')
            if self.solution:
                if self.physics.energy and ((flow and bc.temperature_k is None) or
                                            (bc.kind == 'wall' and bc.heat_flux_w_m2 is None and bc.temperature_k is None)):
                    raise ValueError(f'boundaries.{role}: explicit inlet/backflow temperature or wall thermal condition required')
                key = {'velocity-inlet': 'velocity_m_s', 'mass-flow-inlet': 'mass_flow_kg_s',
                       'pressure-inlet': 'total_pressure', 'pressure-outlet': 'gauge_pressure',
                       'pressure-far-field': 'mach_number'}.get(bc.kind)
                if key and getattr(bc, key) is None:
                    raise ValueError(f'boundaries.{role}.{key} required')
                if bc.kind == 'pressure-far-field':
                    if bc.gauge_pressure is None:
                        raise ValueError(f'boundaries.{role}.gauge_pressure required')
                    if bc.flow_direction is None and bc.angle_of_attack_deg is None:
                        raise ValueError(f'boundaries.{role}: pressure-far-field requires flow_direction or angle_of_attack_deg')
                if turbulent:
                    if is_sa:
                        if bc.viscosity_ratio is None:
                            raise ValueError(f'boundaries.{role}: spalart-allmaras requires viscosity_ratio')
                    elif bc.turbulence_intensity is None:
                        raise ValueError(f'boundaries.{role}: turbulence intensity and length/viscosity scale required')
            zones.add(bc.zone)
            ids.add(bc.zone_id)
            if bc.heat_flux_w_m2 is not None and not self.physics.energy:
                raise ValueError(f'boundaries.{role}: heat flux requires energy')
            if bc.wall_velocity_m_s is not None and len(bc.wall_velocity_m_s) != self.source.dimension:
                raise ValueError(f'boundaries.{role}.wall_velocity_m_s: length must match source.dimension')
            if bc.shear_stress_pa is not None and len(bc.shear_stress_pa) != self.source.dimension:
                raise ValueError(f'boundaries.{role}.shear_stress_pa: length must match source.dimension')
            cond = bc.si(f'boundaries.{role}', named_expressions=self.named_expressions)
            if bc.kind == 'pressure-far-field' and bc.angle_of_attack_deg is not None:
                rad = math.radians(float(bc.angle_of_attack_deg))
                if self.source.dimension == 2:
                    cond['flow_direction'] = [math.cos(rad), math.sin(rad)]
                else:
                    cond['flow_direction'] = [math.cos(rad), 0.0, math.sin(rad)]
            conditions[role] = cond
            bindings[role] = {'zone': bc.zone, 'zone_id': bc.zone_id}
        resolved_groups = resolve_entity_groups(
            self.entity_groups,
            boundaries=conditions,
            bindings=bindings,
            regions=self.regions,
        )
        ref_dump = self.reference_values.model_dump(exclude_none=True) if self.reference_values else None
        resolved_measurements = validate_and_resolve_measurements(
            self.measurements,
            dimension=self.source.dimension,
            boundaries=conditions,
            bindings=bindings,
            regions=self.regions,
            resolved_entity_groups=resolved_groups,
            reference_values=ref_dump,
        )
        length = self.characteristic_length.length_m('characteristic_length')
        fluid_dump = fluid.model_dump(exclude_none=True)
        if not mixture and fluid_dump.get('density_law') == 'constant':
            fluid_dump.pop('density_law', None)
        if not mixture and fluid_dump.get('viscosity_law') == 'constant':
            fluid_dump.pop('viscosity_law', None)
        return {'schema_version': 2, 'source': source, 'bindings': bindings, 'boundaries': conditions,
                'regions': self.regions, 'physics': physics_dict,
                'solution': solution,
                'regime': {'energy': self.physics.energy, 'turbulent': self.physics.turbulence != 'laminar',
                           'compressible': bool(self.physics.compressible), 'reacting': reacting, 'axisymmetric': axisymmetric},
                'fluid': fluid_dump,
                'operating_point': {'characteristic_length_m': length},
                'tolerances': self.acceptance.model_dump(exclude_none=True),
                'resource_limits': self.resources.model_dump(exclude_none=True),
                **({'named_expressions': {k: v.model_dump(exclude_none=True) for k, v in self.named_expressions.items()}}
                   if self.named_expressions else {}),
                **({'entity_groups': {k: v.model_dump(exclude_none=True) for k, v in self.entity_groups.items()},
                    'resolved_entity_groups': resolved_groups} if self.entity_groups else {}),
                **({'reference_values': ref_dump} if ref_dump else {}),
                **({'measurements': resolved_measurements} if resolved_measurements else {}),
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
        physical.pop('figures', None)
        physical['source'] = {k: v for k, v in spec['source'].items() if k in ('dimension', 'planar_depth_m')}
    return spec, physical

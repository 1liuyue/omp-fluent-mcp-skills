"""Validated input fields shared by the project schemas."""
from __future__ import annotations

import math
import re
import sys
from decimal import Decimal
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .expressions import ExpressionRef, NamedExpression, SinusoidalLaw, resolve_expression_source


def unit_direction(values: list[float], name: str) -> list[float]:
    """Keep normal-range rounding stable for frozen specs. Rescale extreme vectors."""
    if not all(map(math.isfinite, values)) or not (scale := max(map(abs, values))):
        raise ValueError(f"{name} must be a finite non-zero vector")
    square = sum(x * x for x in values)
    if not math.isfinite(square) or square < sys.float_info.min:
        values = [x / scale for x in values]
        square = sum(x * x for x in values)
    norm = math.sqrt(square)
    return [x / norm for x in values]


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


def validate_coordinate_scaling(source: dict, mesh: dict | None = None) -> None:
    """Unit conversion has one owner. Case/Data and generated solver inputs are already SI."""
    kind, unit = source.get('kind'), source.get('coord_unit')
    factor = source.get('scale_factor')
    post_mesh = (mesh or {}).get('scale_to_m')
    if kind in ('case', 'case_data') and unit != 'm':
        raise ValueError('source.coord_unit: Case and Case/Data require SI coordinates')
    if factor is not None:
        if (kind != 'mesh' or mesh is not None or type(factor) not in (int, float)
                or factor != {'m': 1., 'mm': .001}.get(unit)):
            raise ValueError('source.scale_factor: only direct mesh import may convert m (1) or mm (0.001) to SI')
    if post_mesh is not None:
        if (kind != 'cad' or unit != 'mm' or type(post_mesh) not in (int, float) or post_mesh != .001
                or not mesh.get('workflow_type')):
            raise ValueError('mesh.scale_to_m: only a millimetre CAD workflow may convert to SI once (0.001)')


class Source(_Strict):
    kind: Literal['mesh', 'case', 'case_data', 'step', 'cad']
    data_rel_path: str | None = Field(default=None, pattern=r'^inputs/[^/]+/[^/]+\.dat\.h5$')
    data_sha256: str | None = Field(default=None, pattern='^[a-f0-9]{64}$')
    cell_count: int | None = Field(default=None, gt=0)
    rel_path: str = Field(pattern=r'^inputs/[^/]+/[^/]+$')
    sha256: str = Field(pattern='^[a-f0-9]{64}$')
    dimension: Literal[2, 3]
    coord_unit: Literal['m', 'mm']
    scale_factor: float | None = Field(default=None, gt=0, strict=True)
    planar_depth: Quantity | None = None
    reference_depth: Quantity | None = None
    allowed_transitions: list[Literal['steady_to_transient', 'bc_expression_update']] = Field(default_factory=list)

    @model_validator(mode='after')
    def check_dimension(self) -> Self:
        validate_coordinate_scaling(self.model_dump())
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
    viscous_heating: Literal[True] | None = None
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
        if self.viscous_heating and (self.solver != 'pressure-based' or not self.compressible):
            raise ValueError('explicit viscous_heating requires pressure-based compressible flow')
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
    measurements: list[str] | None = Field(default=None, min_length=1)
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
    port_statistics: Literal["flow-and-pressure"] | None = None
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


RelaxationField = Literal['pressure', 'mom', 'k', 'omega', 'epsilon', 'turb-viscosity', 'density', 'temperature',
                          'explicit_pressure', 'explicit_momentum']
RelaxationFactor = Annotated[float, Field(gt=0, le=1)]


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
    relaxation: dict[RelaxationField, RelaxationFactor] | None = None

    def check_relaxation(self, solution, physics):
        if self.relaxation is None:
            return
        allowed = set()
        if solution.coupling == 'SIMPLE':
            allowed.update({'pressure', 'mom'})
        if solution.pseudo_time_method == 'off':
            turbulence = {'sst-k-omega': {'k', 'omega'}, 'k-epsilon-realizable': {'k', 'epsilon'}}
            if physics.turbulence in turbulence:
                allowed.update(turbulence[physics.turbulence], {'turb-viscosity'})
            if physics.energy:
                allowed.add('temperature')
            if getattr(physics, 'compressible', False):
                allowed.add('density')
            if solution.coupling == 'Coupled':
                allowed.update({'explicit_pressure', 'explicit_momentum'})
        if (not self.relaxation or not self.relaxation.keys() <= allowed
                or (self.time_mode or physics.time_mode) != 'steady'
                or physics.solver != 'pressure-based' or self.monitor is None):
            raise ValueError('stage.relaxation requires active monitored steady pressure-based controls '
                             'with pseudo time off except SIMPLE pressure/mom')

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
    coupled_amg_termination: float | None = Field(default=None, gt=0, lt=1)
    pseudo_time_method: Literal['off', 'global-time-step', 'local-time-step'] | None = None
    initial_relaxation: dict[Literal['urf_pressure', 'urf_momentum'], float] | None = None

    @model_validator(mode='after')
    def check_initial_relaxation(self):
        if self.coupled_amg_termination is not None and self.coupling != 'Coupled':
            raise ValueError('coupled_amg_termination requires pressure-based Coupled flow')
        changes = self.initial_relaxation
        if changes is not None and (self.coupling not in ('SIMPLE', 'SIMPLEC') or len(changes) != 1
                                    or not 0 < next(iter(changes.values())) <= 1):
            raise ValueError('one segregated-flow relaxation factor in (0,1] required')
        return self


# The same four fields can be set at initialization and overridden by a stage.
_SCALARS = {
    'gauge_pressure': ('gauge_pressure_pa', 'Pa', ('pressure-outlet', 'pressure-far-field')),
    'total_pressure': ('total_pressure_pa', 'Pa', ('pressure-inlet',)),
    'velocity_m_s': ('velocity_m_s', 'm/s', ('velocity-inlet',)),
    'heat_flux_w_m2': ('heat_flux_w_m2', 'W/m2', ('wall',)),
}


def check_absolute_pressures(physics, condition, path, *, always_check_gauge: bool = False) -> None:
    compressible = bool(getattr(physics, 'compressible', False))
    fields = ('gauge_pressure_pa', 'total_pressure_pa', 'supersonic_initial_gauge_pressure_pa') if compressible else (
        ('gauge_pressure_pa',) if always_check_gauge else ()
    )
    if not fields:
        return
    operating = getattr(physics, 'operating_pressure_pa', None)
    if operating is None:
        return
    for field in fields:
        if field not in condition:
            continue
        value = condition[field]
        if isinstance(value, str):
            law = (condition.get('expressions') or {}).get(field) or {}
            if law.get('type') != 'sinusoidal':
                # Arbitrary Fluent expressions have no statically known bounds.
                continue
            value = law['mean_si'] - law['amplitude_si']
        absolute = operating + value
        if not math.isfinite(absolute) or absolute <= 0:
            raise ValueError(f'{path}.{field}: expected positive finite absolute pressure')


def boundary_scalars(values, path, named_expressions, *, update_kind=None, energy=None):
    result, expressions = {}, {}
    for field, (target, unit, kinds) in _SCALARS.items():
        value = getattr(values, field)
        if value is None:
            continue
        location = f'{path}.{field}'
        if update_kind is not None:
            thermal = field == 'heat_flux_w_m2'
            if update_kind not in kinds or (thermal and not energy):
                required = 'thermal wall' if thermal else ' or '.join(kinds)
                raise ValueError(f'{location} requires {required}')
        if isinstance(value, Quantity):
            result[target] = value.si(location, unit, 'kPa', '1000')
        elif isinstance(value, (int, float)):
            result[target] = float(value)
        else:
            result[target], expressions[target] = resolve_expression_source(
                value, expected_si_unit=unit, field_path=location, named_expressions=named_expressions)
    if expressions:
        result['expressions'] = expressions
    return result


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
            self.flow_direction = unit_direction(self.flow_direction, 'flow_direction')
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
        condition.update(boundary_scalars(self, path, named_expressions))
        if self.supersonic_initial_gauge_pressure is not None:
            condition['supersonic_initial_gauge_pressure_pa'] = self.supersonic_initial_gauge_pressure.si(
                f'{path}.supersonic_initial_gauge_pressure', 'Pa', 'kPa', '1000'
            )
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
        if task == 'Import Geometry':
            # The executor gives args_sequence precedence and calls set_state for each item.
            states = step.get('args_sequence', [step.get('args', {})])
            if not states or any(state.get('FileName') != '$SOURCE_PATH' for state in states):
                raise ValueError(
                    f'workflow_tasks[{idx}]: Import Geometry requires FileName="$SOURCE_PATH" '
                    'in each argument state'
                )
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
    scale_to_m: float | None = Field(default=None, gt=0, strict=True)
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

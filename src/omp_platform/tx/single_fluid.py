"""Map v2 single-fluid inputs to the normalized physical contract."""
from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING

from ..convergence.criteria import equations, suggested_observables
from .execution_plan import freeze_schedule, resolve_targets
from .far_field import far_field_reference
from .spec_fields import Mixture, Observable, Stage, boundary_scalars

if TYPE_CHECKING:
    from .simulation_spec import SimulationSpec


def _check_mesh(spec: SimulationSpec):
    if spec.mesh:
        plan = spec.mesh
        names=[*spec.regions,*(bc.zone for bc in spec.boundaries.values())]
        if (len(set(names))!=len(names) or 'interior' in names or any(
                not re.fullmatch(r'[a-z][a-z0-9_.-]*',name) for name in names)):
            raise ValueError('mesh zones must be distinct Fluent identifiers, independent of physical role names')
        if plan.refinements and plan.method!='gmsh-hxt-bl-poly':
            raise ValueError('local ball sizing requires Gmsh')
        external = plan.method == 'external-mesh-import'
        declarative_cad = spec.source.kind == 'cad'
        if declarative_cad:
            if (plan.method != 'fluent-watertight-polyhexcore' or plan.workflow_type is None
                    or not plan.workflow_tasks or spec.source.dimension != 3
                    or not spec.resources.max_wall_seconds or not spec.resources.min_free_disk_gb):
                raise ValueError('CAD workflow requires fluent-watertight-polyhexcore, workflow_type, workflow_tasks, 3D, time and disk budgets')
        else:
            if (spec.source.kind != ('mesh' if external else 'step') or spec.source.dimension != 3
                    or len(spec.regions) != 1 or not spec.resources.max_wall_seconds or not spec.resources.min_free_disk_gb):
                raise ValueError('expected one 3D fluid region, matching mesh source, time and disk budgets')
            if not external and (None in (plan.min_size_m,plan.max_size_m,plan.layers,plan.growth,plan.first_height_m,plan.tolerance)
                    or plan.min_size_m > plan.max_size_m or spec.source.cell_count is not None
                    or any(not plan.min_size_m <= b.size_m < plan.max_size_m for b in plan.refinements)):
                raise ValueError('STEP requires sizing, layers and CAD tolerances, not a predetermined cell count')
            if external:
                if spec.source.cell_count is not None and spec.source.cell_count > plan.max_cells:
                    raise ValueError(f'source.cell_count={spec.source.cell_count} exceeds mesh.max_cells={plan.max_cells}')
                if not plan.producer_tool or not plan.topology or spec.source.coord_unit != 'm' or plan.refinements:
                    raise ValueError('external mesh requires SI provenance and cannot be resized')
            elif (set(plan.selectors) | {plan.remaining_wall}) != set(spec.boundaries) or (
                    plan.remaining_wall in plan.selectors or spec.boundaries[plan.remaining_wall].kind != 'wall'
                    or not all(plan.selectors.values())):
                raise ValueError('each role requires explicit selectors except the confirmed remaining wall')
    elif spec.source.kind in ('step', 'cad'):
        raise ValueError('STEP or CAD source requires a mesh recipe')


def _check_absolute_pressures(physics, condition, path):
    if not physics.compressible:
        return
    for field in ('gauge_pressure_pa', 'total_pressure_pa', 'supersonic_initial_gauge_pressure_pa'):
        if field not in condition:
            continue
        value = condition[field]
        if isinstance(value, str):
            law = condition['expressions'][field]
            if law['type'] != 'sinusoidal':
                # Arbitrary Fluent expressions have no statically known bounds.
                continue
            value = law['mean_si'] - law['amplitude_si']
        absolute = physics.operating_pressure_pa + value
        if not math.isfinite(absolute) or absolute <= 0:
            raise ValueError(f'{path}.{field}: expected positive finite absolute pressure')


def _schedule(spec: SimulationSpec, source, fluid, mixture, reacting, axisymmetric):
    steady_stages: list[Stage] = []
    for idx_s, stage in enumerate(spec.solution.stages):
        eff_mode = stage.time_mode or spec.physics.time_mode
        stage.check_relaxation(spec.solution, spec.physics)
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
        if idx_s == 0 and stage.inherit_solution is True and spec.source.kind != 'case_data':
            raise ValueError('solution.stages[0]: inherit_solution=true requires a case_data source')
        if stage.transient_monitor and stage.transient_monitor.fft_measurement:
            if stage.transient_monitor.fft_measurement not in spec.measurements:
                raise ValueError(
                    f'solution.stages[{idx_s}].transient_monitor.fft_measurement: '
                    f'unknown measurement {stage.transient_monitor.fft_measurement!r}'
                )
    if any(s.monitor for s in steady_stages) and not all(s.monitor for s in steady_stages):
        raise ValueError('all stages of a monitored solution require a monitor')
    species = fluid.species if mixture else []
    names = equations(spec.source.dimension, spec.physics.turbulence, spec.physics.energy, species)
    solution = freeze_schedule(spec.solution, names, spec.physics.turbulence)
    for idx_s, (stage, frozen_s) in enumerate(zip(spec.solution.stages, solution['stages'], strict=True)):
        if stage.boundary_updates:
            norm_updates: dict[str, dict[str, Any]] = {}
            for role, upd in stage.boundary_updates.items():
                bc = spec.boundaries.get(role)
                if bc is None:
                    raise ValueError(f'solution.stages[{idx_s}].boundary_updates.{role}: unknown boundary role')
                norm_updates[role] = boundary_scalars(
                    upd, f'solution.stages[{idx_s}].boundary_updates.{role}', spec.named_expressions,
                    update_kind=bc.kind, energy=spec.physics.energy)
                _check_absolute_pressures(spec.physics, norm_updates[role], f'solution.stages[{idx_s}].boundary_updates.{role}')
            frozen_s['boundary_updates'] = norm_updates
    for stage, frozen in zip(spec.solution.stages, solution['stages'], strict=True):
        if stage.monitor:
            if not all(stage.equations.values()):
                raise ValueError('monitor requires every coupled residual; no frozen equations')
            if stage.monitor.recovery and spec.solution.coupling not in ('SIMPLE', 'SIMPLEC'):
                raise ValueError('relaxation recovery requires a segregated flow scheme')
            monitor = frozen['monitor']
            targets = stage.monitor.observables or {
                name: Observable.model_validate(obs) for name, obs in
                suggested_observables(spec.boundaries, spec.physics.energy, species, reacting=reacting).items()}
            monitor['observables'] = {name: obs.model_dump(exclude_none=True) for name, obs in targets.items()}
            selected = stage.monitor.measurements or []
            if len(set(selected)) != len(selected) or not set(selected) <= spec.measurements.keys():
                raise ValueError('monitor.measurements requires distinct declared report names')
            for name in selected:
                target = spec.measurements[name]
                key = 'measurement:' + name
                if key in targets or not (target.absolute_tol or target.relative_tol):
                    raise ValueError(f'invalid monitored measurement: {name}')
                monitor['observables'][key] = dict(measurement=name, absolute_tol=target.absolute_tol or 0.,
                                                   relative_tol=target.relative_tol or 0.)
            for name, obs in targets.items():
                bc = spec.boundaries.get(obs.role)
                if not name or not bc or bc.kind in ('symmetry', 'axis') or (bc.kind == 'wall' and obs.field != 'heat_rate_w'):
                    raise ValueError('observable requires a named, applicable boundary role')
                if obs.reference_role is not None:
                    ref = spec.boundaries.get(obs.reference_role)
                    if (obs.field != 'pressure_pa' or not ref or ref.kind in ('wall', 'symmetry', 'axis')
                            or obs.reference_role == obs.role):
                        raise ValueError('pressure difference requires two distinct flow ports')
                if obs.field in ('temperature_k', 'heat_rate_w') and not spec.physics.energy:
                    raise ValueError('thermal observable requires energy')
                if obs.field == 'mass_fraction':
                    if not mixture or obs.species not in fluid.species:
                        raise ValueError('unknown monitored species')
                elif obs.species is not None:
                    raise ValueError('species requires mass_fraction')
    if (spec.solution.initialization == 'resume') != (spec.source.kind == 'case_data'):
        raise ValueError('resume requires a paired source and forbids reinitialization')
    if spec.physics.operating_pressure_pa is None:
        raise ValueError('solution requires an operating pressure')
    if spec.source.dimension == 2 and not axisymmetric and (source['planar_depth_m'] != 1 or source['reference_depth_m'] != 1):
        raise ValueError('solver execution currently supports unit depth only')
    return solution


def _conditions(spec: SimulationSpec, fluid, mixture, axisymmetric):
    zones, ids, conditions, bindings = set(), set(), {}, {}
    has_far_field = any(bc.kind == 'pressure-far-field' for bc in spec.boundaries.values())
    if has_far_field and (not spec.physics.compressible or fluid.density_law != 'ideal-gas' or not spec.physics.energy):
        raise ValueError('pressure-far-field requires compressible=true, density_law="ideal-gas" and energy=true')
    for role, bc in spec.boundaries.items():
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
        turbulent = flow and spec.physics.turbulence != 'laminar'
        is_sa = spec.physics.turbulence == 'spalart-allmaras'
        has_turb_len = bc.viscosity_ratio is not None or bc.hydraulic_diameter_m is not None
        if is_sa and turbulent:
            if not has_turb_len and bc.turbulence_intensity is not None:
                raise ValueError(f'boundaries.{role}: invalid turbulence parameter pair')
        elif (bc.turbulence_intensity is None) != (not has_turb_len) or (
                not turbulent and bc.turbulence_intensity is not None):
            raise ValueError(f'boundaries.{role}: invalid turbulence parameter pair')
        if bc.temperature_k is not None and not ((flow or bc.kind == 'wall') and spec.physics.energy):
            raise ValueError(f'boundaries.{role}: temperature requires a thermal flow port or wall')
        if bc.flow_direction is not None and len(bc.flow_direction) != spec.source.dimension:
            raise ValueError(f'boundaries.{role}.flow_direction: length must match source.dimension')
        if spec.solution:
            if spec.physics.energy and ((flow and bc.temperature_k is None) or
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
        if bc.heat_flux_w_m2 is not None and not spec.physics.energy:
            raise ValueError(f'boundaries.{role}: heat flux requires energy')
        if bc.wall_velocity_m_s is not None and len(bc.wall_velocity_m_s) != spec.source.dimension:
            raise ValueError(f'boundaries.{role}.wall_velocity_m_s: length must match source.dimension')
        if bc.shear_stress_pa is not None and len(bc.shear_stress_pa) != spec.source.dimension:
            raise ValueError(f'boundaries.{role}.shear_stress_pa: length must match source.dimension')
        cond = bc.si(f'boundaries.{role}', named_expressions=spec.named_expressions)
        _check_absolute_pressures(spec.physics, cond, f'boundaries.{role}')
        if bc.kind == 'pressure-far-field' and bc.angle_of_attack_deg is not None:
            rad = math.radians(float(bc.angle_of_attack_deg))
            if spec.source.dimension == 2:
                cond['flow_direction'] = [math.cos(rad), math.sin(rad)]
            else:
                cond['flow_direction'] = [math.cos(rad), 0.0, math.sin(rad)]
        conditions[role] = cond
        bindings[role] = {'zone': bc.zone, 'zone_id': bc.zone_id}
    return conditions, bindings


def normalize_single(spec: SimulationSpec):
    source = spec.source.si()
    axisymmetric = spec.source.dimension == 2 and spec.physics.two_dim_space == 'axisymmetric'
    if spec.physics.two_dim_space is not None and spec.source.dimension != 2:
        raise ValueError('physics.two_dim_space applies only to 2D')
    if spec.source.dimension == 2:
        if axisymmetric and spec.source.planar_depth is not None:
            raise ValueError('axisymmetric 2D does not use planar_depth')
        if not axisymmetric and spec.source.planar_depth is None:
            raise ValueError('planar_depth required only for planar 2D')
    if not spec.physics.energy and (spec.acceptance.energy_balance_abs_tol_w is not None or spec.acceptance.energy_reference_w is not None):
        raise ValueError('energy balance limits require energy')
    if spec.figure_style and not spec.figures:
        raise ValueError('figure_style requires at least one planned figure')
    if not spec.confirmed:
        raise ValueError('physical specification requires confirmation')
    if any(not key.strip() for group in (spec.regions, spec.materials, spec.boundaries) for key in group):
        raise ValueError('empty role or region name')
    if set(spec.regions.values()) != set(spec.materials):
        raise ValueError('regions must reference the declared material')
    _check_mesh(spec)
    fluid = next(iter(spec.materials.values()))
    mixture = isinstance(fluid, Mixture)
    if spec.physics.viscous_heating and mixture:
        raise ValueError('explicit viscous_heating requires a single ideal gas')
    reacting = spec.physics.reactions in ('eddy-dissipation', 'finite-rate-eddy-dissipation')
    if reacting and (not mixture or not spec.physics.energy or not fluid.fluent_database_mixture):
        raise ValueError('volumetric reactions require a Mixture with fluent_database_mixture and energy enabled')
    if spec.physics.turbulent_schmidt is not None and (not mixture or spec.physics.turbulence == 'laminar'):
        raise ValueError('turbulent Schmidt requires turbulent species transport')
    if spec.physics.enhanced_wall and spec.physics.turbulence != 'k-epsilon-realizable':
        raise ValueError('enhanced wall treatment requires realizable k-epsilon')
    if mixture and (len(set(fluid.species)) != len(fluid.species) or not all(fluid.species)):
        raise ValueError('mixture requires distinct non-empty species names')
    if mixture and not reacting and (spec.physics.energy or spec.acceptance.species_balance_rel_tol is None):
        raise ValueError('isothermal mixture requires distinct species and a species balance tolerance')
    if spec.physics.compressible and fluid.density_law != 'ideal-gas':
        raise ValueError('compressible flow requires fluid density_law="ideal-gas"')
    if not mixture and fluid.viscosity_law == 'sutherland' and not spec.physics.energy:
        raise ValueError('sutherland viscosity requires energy=true')
    if spec.solution and spec.solution.flux_type is not None and not spec.physics.solver.startswith('density-based'):
        raise ValueError('solution.flux_type requires a density-based solver')
    if spec.solution and spec.physics.solver.startswith('density-based') and spec.solution.coupling is not None:
        raise ValueError('density-based solver does not use pressure-velocity coupling')
    physics_dict = spec.physics.model_dump(exclude_none=True)
    if not spec.physics.compressible:
        physics_dict.pop('compressible', None)
    if spec.physics.time_mode == 'transient':
        physics_dict.setdefault('transient_formulation', 'second-order-implicit')
    solution = _schedule(spec, source, fluid, mixture, reacting, axisymmetric) if spec.solution else None
    if spec.physics.energy and not reacting and (
            fluid.specific_heat_j_kg_k is None or fluid.thermal_conductivity_w_m_k is None
            or (spec.acceptance.energy_balance_rel_tol is None and spec.acceptance.energy_balance_abs_tol_w is None)):
        raise ValueError('energy requires heat capacity, conductivity and energy tolerance')
    if spec.acceptance.energy_reference_w is not None and spec.acceptance.energy_balance_rel_tol is None:
        raise ValueError('energy_reference_w requires a relative tolerance')
    if (spec.solution and spec.physics.energy and not reacting
            and spec.acceptance.energy_balance_rel_tol is not None
            and spec.acceptance.energy_reference_w is None
            and not any((b.heat_flux_w_m2 or (b.kind == 'wall' and b.temperature_k is not None)) for b in spec.boundaries.values())):
        raise ValueError('adiabatic balance requires energy_reference_w or an absolute-only tolerance in W')
    conditions, bindings = _conditions(spec, fluid, mixture, axisymmetric)
    resolved_groups, ref_dump, resolved_measurements = resolve_targets(spec, conditions, bindings, spec.regions)
    length = spec.characteristic_length.length_m('characteristic_length')
    fluid_dump = fluid.model_dump(exclude_none=True)
    if not mixture and fluid_dump.get('density_law') == 'constant':
        fluid_dump.pop('density_law', None)
    if not mixture and fluid_dump.get('viscosity_law') == 'constant':
        fluid_dump.pop('viscosity_law', None)
    normalized = {
        'schema_version': 2, 'source': source, 'bindings': bindings, 'boundaries': conditions,
        'regions': spec.regions, 'physics': physics_dict,
        'solution': solution,
        'regime': {'energy': spec.physics.energy, 'turbulent': spec.physics.turbulence != 'laminar',
                   'compressible': bool(spec.physics.compressible), 'reacting': reacting, 'axisymmetric': axisymmetric},
        'fluid': fluid_dump,
        'operating_point': {'characteristic_length_m': length},
        'tolerances': spec.acceptance.model_dump(exclude_none=True),
        'resource_limits': spec.resources.model_dump(exclude_none=True),
        **({'named_expressions': {k: v.model_dump(exclude_none=True) for k, v in spec.named_expressions.items()}}
           if spec.named_expressions else {}),
        **({'entity_groups': {k: v.model_dump(exclude_none=True) for k, v in spec.entity_groups.items()},
            'resolved_entity_groups': resolved_groups} if spec.entity_groups else {}),
        **({'reference_values': ref_dump} if ref_dump else {}),
        **({'measurements': resolved_measurements} if resolved_measurements else {}),
        **({'mesh': spec.mesh.model_dump(exclude_none=True)} if spec.mesh else {}),
        **({'figure_style': spec.figure_style.model_dump(exclude_none=True)} if spec.figure_style else {}),
        **({'figures': spec.figures} if spec.figures else {})
    }
    if solution and any(bc['kind'] == 'pressure-far-field' for bc in conditions.values()):
        far_field_reference(normalized)
    return normalized

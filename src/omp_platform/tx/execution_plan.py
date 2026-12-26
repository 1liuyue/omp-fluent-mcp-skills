"""Common physical normalization and stage compilation for both public schemas."""
from __future__ import annotations

from ..convergence.criteria import residual_plan
from .entities import resolve_entity_groups
from .measurements import validate_and_resolve_measurements, validate_measurement_targets
from .ir_types import PatchOp
from .spec_fields import validate_coordinate_scaling


def resolve_targets(spec, conditions, bindings, regions, *, region_bindings=None, interfaces=None):
    validate_coordinate_scaling(spec.source.model_dump(), spec.mesh.model_dump() if spec.mesh else None)
    topology = dict(boundaries=conditions, bindings=bindings, regions=regions, region_bindings=region_bindings)
    groups = resolve_entity_groups(spec.entity_groups, **topology, interfaces=interfaces)
    reference = spec.reference_values.model_dump(exclude_none=True) if spec.reference_values else None
    measurements = validate_and_resolve_measurements(
        spec.measurements, dimension=spec.source.dimension, **topology,
        resolved_entity_groups=groups, reference_values=reference,
        vof_phases=(spec.vof.primary, spec.vof.secondary) if getattr(spec, 'vof', None) else ())
    validate_measurement_targets(measurements, spec.physics.model_dump(), regions, region_bindings)
    return groups, reference, measurements


def freeze_schedule(solution, equations, turbulence):
    """Freeze solver defaults once, including SP0's first-order turbulence defaults."""
    result = solution.model_dump(exclude_none=True)
    fields = {'k-epsilon-realizable': ('k', 'epsilon'), 'spalart-allmaras': ('nut',)}.get(turbulence)
    if fields:
        schemes = result['stages'][-1].setdefault('discretization', {})
        if any(schemes.get(k) == 'first-order-upwind' for k in fields):
            raise ValueError('final stage must restore second-order discretization for ' + ' and '.join(fields))
        for key in fields:
            schemes.setdefault(key, 'second-order-upwind')
    limits, sources = residual_plan(
        equations, solution.residual_criteria, [s.monitor.residual_limits for s in solution.stages if s.monitor],
        scaling=solution.residual_scaling, normalize=solution.normalize_residuals)
    result['residual_criteria'] = limits
    for stage in result['stages']:
        if 'monitor' in stage:
            stage['monitor'].update(policy_version=3, residual_limits=limits.copy(), residual_sources=sources.copy())
    return result


def attach_reports(settings, spec):
    validate_measurement_targets(spec.get('measurements'), spec['physics'], spec['regions'], spec.get('region_bindings'))
    for key in ('named_expressions', 'reference_values', 'measurements', 'resolved_entity_groups'):
        if spec.get(key):
            settings[key] = spec[key]
    scale = spec['source'].get('integral_scale', 1.)
    if scale != 1. and settings.get('measurements'):
        # Match the existing planar depth correction for dimensional integrals only.
        settings['measurements'] = {
            name: dict(entry, integral_scale=scale) if (entry.get('field') == 'mass_flow_kg_s'
                or (entry['kind'] == 'force' and not entry['scaled'])) else entry
            for name, entry in settings['measurements'].items()
        }


def dual_time_parameters(time_step_count, max_iter_per_step):
    if any(type(x) is not int or x <= 0 for x in (time_step_count, max_iter_per_step)):
        raise ValueError('dual_time_iterate requires positive integer counts')
    return dict(time_step_count=time_step_count, max_iter_per_step=max_iter_per_step)


def compile_schedule(spec, ops, expected):
    """Append the canonical numeric controls, initialization, stages and final verification."""
    cfg = spec['solution']
    controls = {k: v for k, v in cfg.items() if k not in ('stages', 'initialization', 'initial_relaxation')}
    ops.append(PatchOp('setup_numerics', 20, controls))
    if spec['source']['kind'] != 'case_data':
        initialization = {'method': cfg['initialization']}
        if spec.get('vof'):
            from .vof import compile_patch
            initialization['volume_fraction_patch'] = compile_patch(spec)
            if spec['vof'].get('static_initialization'):
                from .vof_static import compile_pressure
                from .vof_probe import sst_seed
                initialization.update(pressure=compile_pressure(spec), sst_seed=sst_seed(spec))
        ops.append(PatchOp('initialize', 25, initialization))
    if cfg.get('initial_relaxation'):
        key, value = next(iter(cfg['initial_relaxation'].items()))
        ops.append(PatchOp('set_relaxation', 27, {'name': key, 'value': value}))
    for i, stage in enumerate(cfg['stages']):
        params = dict(stage)
        if spec.get('vof') and spec['physics']['time_mode'] == 'transient':
            cfg_vof = spec['vof']
            params['phase_history'] = dict(
                relative_path='solve/time_history.jsonl', phases=[cfg_vof['primary'], cfg_vof['secondary']],
                vent_zone=spec['bindings'][cfg_vof['vent']]['zone'], positive_into_domain=True,
                dual_time_iterate=dual_time_parameters(stage['batch_time_steps'], stage['max_iter_per_step']))
            expected['phase_transient_balance_verified'] = True
        if stage.get('boundary_updates'):
            params['boundary_updates'] = {
                spec['bindings'][role]['zone']: dict(update, role=role, kind=spec['boundaries'][role]['kind'])
                for role, update in stage['boundary_updates'].items()
            }
        ops.append(PatchOp('solve_stage', 30 + i, params))
    count = len(cfg['stages'])
    ops.append(PatchOp('save_verify', 30 + count, {}))
    expected.update(setup_verified=True, solution_available=True, stages_verified=count, final_verified=True)

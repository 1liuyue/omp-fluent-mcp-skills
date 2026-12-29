"""Common physical normalization and stage compilation for both public schemas."""
from __future__ import annotations

from ..convergence.criteria import residual_plan
from .entities import resolve_entity_groups
from .measurements import validate_and_resolve_measurements, validate_measurement_targets
from .ir_types import PatchOp, is_finite_number
from .spec_fields import validate_coordinate_scaling


def resolve_targets(spec, conditions, bindings, regions, *, region_bindings=None, interfaces=None):
    validate_coordinate_scaling(spec.source.model_dump(), spec.mesh.model_dump() if spec.mesh else None)
    topology = dict(boundaries=conditions, bindings=bindings, regions=regions, region_bindings=region_bindings)
    groups = resolve_entity_groups(spec.entity_groups, **topology, interfaces=interfaces)
    reference = spec.reference_values.model_dump(exclude_none=True) if spec.reference_values else None
    measurements = validate_and_resolve_measurements(
        spec.measurements, dimension=spec.source.dimension, **topology,
        resolved_entity_groups=groups, reference_values=reference)
    validate_measurement_targets(measurements, spec.physics.model_dump(), regions, region_bindings)
    return groups, reference, measurements


def freeze_schedule(solution, equations, turbulence):
    """Freeze solver defaults once, including SP0's first-order turbulence defaults."""
    result = solution.model_dump(exclude_none=True)
    fields = {'k-epsilon-realizable': ('k', 'epsilon'), 'spalart-allmaras': ('nut',)}.get(turbulence)
    # Preserve existing SST snapshots and their readback checks. A prior explicit
    # downgrade can leak first order into a later stage through inheritance.
    if turbulence == 'sst-k-omega' and any(
            stage.get('discretization', {}).get(key) == 'first-order-upwind'
            for stage in result['stages'] for key in ('k', 'omega')):
        fields = ('k', 'omega')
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


def compile_schedule(spec, ops, expected):
    """Append the canonical numeric controls, initialization, stages and final verification."""
    cfg = spec['solution']
    controls = {k: v for k, v in cfg.items() if k not in ('stages', 'initialization', 'initial_relaxation')}
    ops.append(PatchOp('setup_numerics', 20, controls))
    if spec['source']['kind'] != 'case_data':
        ops.append(PatchOp('initialize', 25, {'method': cfg['initialization']}))
    if 'initial_relaxation' in cfg:
        changes = cfg['initial_relaxation']
        if not isinstance(changes, dict) or len(changes) != 1:
            raise ValueError('initial_relaxation requires exactly one adjustment')
        (key, value), = changes.items()
        if key not in {'urf_pressure', 'urf_momentum'} or not is_finite_number(value) or not 0 < value <= 1:
            raise ValueError('invalid initial relaxation factor')
        ops.append(PatchOp('set_relaxation', 27, {'name': key, 'value': value}))
    if not cfg['stages']:
        raise ValueError('solve_spec requires at least one stage')
    for i, stage in enumerate(cfg['stages']):
        if type(stage.get('iterations')) is not int or stage['iterations'] <= 0:
            raise ValueError(f'stages.{i}.iterations must be a positive integer')
        params = dict(stage)
        if stage.get('boundary_updates'):
            params['boundary_updates'] = {
                spec['bindings'][role]['zone']: dict(update, role=role, kind=spec['boundaries'][role]['kind'])
                for role, update in stage['boundary_updates'].items()
            }
        ops.append(PatchOp('solve_stage', 30 + i, params))
    count = len(cfg['stages'])
    ops.append(PatchOp('save_verify', 30 + count, {}))
    expected.update(setup_verified=True, solution_available=True, stages_verified=count, final_verified=True)

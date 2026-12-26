"""Version-local Settings adapter for frozen steady-flow operations."""
from __future__ import annotations

from contextlib import contextmanager
import math
import re
from pathlib import Path

from omp_platform.post import parse_fluent_trn
from .shared_boundaries import choice_node as _choice, same_value as _same, setting_node as _setting
from .shared_expressions import apply_named_expressions, apply_scalar_or_expression, boundary_value
from .shared_physics import (
    _ensure_species_mixture, _flow_boundaries, _flow_models, _fluent_time_value, _mixture_species_names, inlet_mode,
)
from .shared_setup import configure_flow


def _pseudo_time_node(formulation):
    # SP0 exposes a group. Writing a string to that group triggers Scheme ASSQ.
    if hasattr(formulation, 'allowed_values'):
        return formulation
    active = [node for name in ('coupled_solver', 'segregated_solver', 'density_based_solver')
              if (node := getattr(formulation, name, None)) is not None and node.is_active()]
    if len(active) != 1:
        raise ValueError('expected_one_active_pseudo_time_formulation')
    return active[0]


def _set_courant(sol, params):
    """Use the active solver's control after the pseudo-time mode has been selected."""
    if params.get('coupling') == 'Coupled':
        group = sol.controls.p_v_controls
        if not group.is_active() or 'flow_courant_number' not in group.get_state():
            raise ValueError('inactive_coupled_flow_courant_number')
        _setting(group.flow_courant_number, float(params['courant_number']), True, 'flow_courant_number')
    else:
        _setting(sol.controls.courant_number, float(params['courant_number']), True, 'courant_number')


def _coupled_amg(sol, target, *, write):
    """Tighten the inner linear solve without changing the outer residual criteria."""
    mg = sol.controls.advanced.multi_grid.mg_controls
    state = mg.get_state()
    names = [k for k in ('flow', 'pressure-coupled') if k in state and 'termination_criteria' in state[k]]
    if len(names) != 1:
        raise ValueError(f'unavailable_coupled_amg_termination:{sorted(state)}')
    key, = names
    if write and target > state[key]['termination_criteria']:
        raise ValueError('cannot_loosen_coupled_amg_termination')
    value = _setting(mg[key].termination_criteria, target, write, 'coupled_amg_termination')
    return dict(equation=key, value=value)


def numerics(session, params):
    sol = session.settings.solution
    basis = None
    if 'residual_scaling' in params:
        basis = dict(scaling=params['residual_scaling'], normalize=params['normalize_residuals'])
        # Never reinterpret an imported case's normalization history by changing its scaling.
        # However, an imported case with convergence checks disabled ('none') may enable 'absolute'.
        opts = sol.monitor.residual.options
        if opts.criterion_type.get_state() == 'none':
            _setting(opts.criterion_type, 'absolute', True, 'residual criterion')
        verify_residual_basis(opts.get_state(), basis)
    if 'coupling' in params:
        _setting(sol.methods.p_v_coupling.flow_scheme, params['coupling'], True, 'coupling')
    if 'flux_type' in params:
        ft_parent = sol.methods.flux_type.dbns_cases
        ft_node = getattr(ft_parent, 'flux_type', ft_parent)
        _choice(ft_node, params['flux_type'], True, 'flux_type')
    if 'pseudo_time_method' in params:
        ptm = _pseudo_time_node(sol.methods.pseudo_time_method.formulation)
        _choice(ptm, params['pseudo_time_method'], True, 'pseudo_time_method')
    if 'courant_number' in params:
        _set_courant(sol, params)
    if 'coupled_amg_termination' in params:
        _coupled_amg(sol, params['coupled_amg_termination'], write=True)
    _apply_residual_criteria(sol, params['residual_criteria'])
    controls = read_controls(session, basis)
    if 'coupled_amg_termination' in params:
        controls['coupled_amg_termination'] = _coupled_amg(sol, params['coupled_amg_termination'], write=False)
    if 'flux_type' in params:
        controls['flux_type'] = _choice(ft_node, params['flux_type'], False, 'flux_type')
    return controls


def _apply_residual_criteria(sol, criteria):
    for name, criterion in criteria.items():
        eq = sol.monitor.residual.equations[name]
        _setting(eq.monitor, True, True, f'{name}.monitor')
        _setting(eq.check_convergence, True, True, f'{name}.check_convergence')
        _setting(eq.absolute_criteria, criterion, True, name)


def verify_residual_basis(options, expected):
    values = options.get('residual_values', {})
    scale = values.get('scale_residuals')
    local = values.get('compute_local_scale')
    if scale is False:
        scaling = 'unscaled'
    elif scale is True and local is False:
        scaling = 'global'
    elif scale is True and local is True:
        scaling = values.get('reporting_option')
    else:
        raise ValueError('missing_residual_scaling')
    _same('residual scaling', expected['scaling'], scaling)
    _same('residual normalization', expected['normalize'], options.get('normalize'))
    _same('residual criterion', 'absolute', options.get('criterion_type'))
    _same('residual transcript', True, options.get('print'))
    return dict(scaling=scaling, normalize=options['normalize'], criterion=options['criterion_type'],
                compute_local_scale=local, print=options['print'])


def read_controls(session, basis=None):
    sol = session.settings.solution
    relaxation = {}
    for name in ('p_v_controls', 'relaxation_factor', 'under_relaxation', 'pseudo_time_explicit_relaxation_factor'):
        node = getattr(sol.controls, name)
        if node.is_active():
            relaxation[name] = node.get_state()
    cn = getattr(sol.controls, 'courant_number', None)
    if cn is not None and hasattr(cn, 'is_active') and cn.is_active():
        relaxation['courant_number'] = cn.get_state()
    if not relaxation:
        raise ValueError('No applicable relaxation controls available')
    criteria = sol.monitor.residual.equations.get_state()
    return {**({'residual_basis': verify_residual_basis(sol.monitor.residual.options.get_state(), basis)}
               if basis else {}),
            'coupling': sol.methods.p_v_coupling.flow_scheme.get_state() if sol.methods.p_v_coupling.is_active() else None,
            'equations': sol.controls.equations.get_state(),
            'discretization': sol.methods.discretization_scheme.get_state(), 'relaxation': relaxation,
            'residual_criteria': criteria}


def verify_settings(session, settings, methods, phase, *, params=None, final=False):
    """Pin applicable implicit defaults after setup; only declared stage/URF deltas are allowed."""
    from copy import deepcopy
    snapshot = configure_flow(session, settings, write=False)
    if 'regional' in settings and snapshot != methods['regional_settings']:
        raise ValueError('regional_settings_drift:' + phase)
    observed = read_controls(session, settings.get('residual_basis'))
    if 'coupled_amg_termination' in methods:
        observed['coupled_amg_termination'] = _coupled_amg(
            session.settings.solution, methods['coupled_amg_termination']['value'], write=False)
    if 'flux_type' in methods:
        group = session.settings.solution.methods.flux_type.dbns_cases
        observed['flux_type'] = _choice(getattr(group, 'flux_type', group), methods['flux_type'], False, 'flux_type')
    if 'residual_basis' in settings:
        verify_residual_criteria(observed['residual_criteria'], settings['residual_criteria'])
    species = settings.get('material', {}).get('species')
    visc = session.settings.setup.models.viscous
    model = settings['physics'].get('turbulence')
    wall = visc.near_wall_treatment.wall_treatment.get_state() if model=='k-epsilon-realizable' else None
    observed['wall_treatment'] = wall
    if species:
        mixture = session.settings.setup.materials.mixture[settings['material']['name']]
        _same('species order', species, _mixture_species_names(mixture))
        if model!='laminar':
            _same('Schmidt UDF', 'none', session.rp_vars('udf/viscous/schmidt-fcn').strip('"'))
            observed['schmidt'] = session.rp_vars('species/sct')
            if not 0 < observed['schmidt'] < math.inf:
                raise ValueError('invalid_schmidt')
    if params and params.get('monitor'):
        equations = observed['equations']
        if 'regional' in settings and settings['physics']['solver'] == 'conduction':
            if not equations or equations.get('temperature') is not True or equations.get('flow') is not False:
                raise ValueError('disabled_monitored_equations')
        elif not equations or not all(equations.values()):
            raise ValueError('disabled_monitored_equations')
        for name in params['monitor']['residual_limits']:
            if observed['residual_criteria'].get(name, {}).get('monitor') is not True:
                raise ValueError('unmonitored_equation:'+name)
    audits = methods.setdefault('settings_audit', [])
    if audits and settings['physics'].get('viscous_heating'):
        _same('energy_options', audits[0]['observed_setup']['energy_options'], snapshot['energy_options'])
    expected = deepcopy(audits[-1]['controls']) if audits else {k:methods[k] for k in observed if k in methods}
    check_controls(expected, observed, methods, phase, params, final)
    audits.append(dict(phase=phase, controls=observed, observed_setup=snapshot))


def verify_residual_criteria(observed, expected):
    for name, limit in expected.items():
        row = observed.get(name, {})
        for key in ('monitor', 'check_convergence'):
            _same(name + '.' + key, True, row.get(key))
        value = row.get('absolute_criteria')
        if type(value) not in (float, int) or not math.isclose(limit, value, rel_tol=1e-12):
            raise ValueError(f'{name}.absolute_criteria: expected {limit}, observed {value}')


def _stage_relaxation(params):
    groups = {}
    for key, value in (params.get('relaxation') or {}).items():
        if key in ('explicit_pressure', 'explicit_momentum'):
            groups.setdefault('p_v_controls', {})[key + '_under_relaxation'] = value
        else:
            groups.setdefault('under_relaxation', {})[key] = value
    return groups


def check_controls(expected, observed, methods, phase, params, final):
    if params:
        for key in ('equations','discretization'):
            if params[key]:
                expected[key].update(params[key])
        for group, changes in _stage_relaxation(params).items():
            expected['relaxation'][group].update(changes)
    changes = {}
    if 'adjustment' in methods:
        adj = methods['adjustment']
        changes[adj['name']] = adj['observed']
    for item in methods.get('recoveries', ()):
        changes.update(item['change'])
    for name, value in changes.items():
        field = {'urf_pressure':'pressure','urf_momentum':'mom'}[name]
        expected['relaxation']['under_relaxation'][field] = value
    for key, value in expected.items():
        if observed[key] != value:
            raise ValueError(f'settings_drift:{phase}:{key}: {value!r} -> {observed[key]!r}')
    if final and 'first-order-upwind' in observed['discretization'].values():
        bad = sorted(k for k, v in observed['discretization'].items() if v == 'first-order-upwind')
        raise ValueError(f'first_order_final_not_allowed:{bad}')


_BC_UPDATE_NODES: dict[tuple[str, str], tuple[str, str]] = {
    ('pressure-outlet', 'gauge_pressure_pa'): ('momentum', 'gauge_pressure'),
    ('pressure-far-field', 'gauge_pressure_pa'): ('momentum', 'gauge_pressure'),
    ('pressure-inlet', 'total_pressure_pa'): ('momentum', 'gauge_total_pressure'),
    ('velocity-inlet', 'velocity_m_s'): ('momentum', 'velocity'),
    ('wall', 'heat_flux_w_m2'): ('thermal', 'heat_flux'),
}


def apply_boundary_updates(session, boundary_updates: dict, *, write: bool = True, settings: dict | None = None) -> list[dict]:
    """Apply allowlisted scalar/expression boundary updates and return exact before/after receipts."""
    setup = session.settings.setup
    transitions: list[dict] = []
    for zone, upd in sorted(boundary_updates.items()):
        kind = upd['kind']
        group = getattr(setup.boundary_conditions, kind.replace('-', '_'))
        bc = group[zone]
        for field in ('gauge_pressure_pa', 'total_pressure_pa', 'velocity_m_s', 'heat_flux_w_m2'):
            if field not in upd:
                continue
            mapping = _BC_UPDATE_NODES.get((kind, field))
            if mapping is None:
                raise ValueError(f'unsupported_boundary_update:{zone}:{kind}:{field}')
            section, attr = mapping
            node = getattr(getattr(bc, section), attr).value
            before = node.get_state()
            after = apply_scalar_or_expression(node, boundary_value(upd, field), write=write, key=f'{zone}.{field}')
            transitions.append(
                {
                    'transition': 'bc_expression_update' if isinstance(upd[field], str) else 'bc_scalar_update',
                    'zone': zone,
                    'role': upd.get('role'),
                    'field': field,
                    'before': before,
                    'after': after,
                }
            )
            if settings is not None and zone in settings.get('conditions', {}):
                settings['conditions'][zone][field] = upd[field]
                if isinstance(upd.get('expressions'), dict) and field in upd['expressions']:
                    settings['conditions'][zone].setdefault('expressions', {})[field] = upd['expressions'][field]
    return transitions


def apply_restart_transitions(session, settings: dict, methods: dict | None = None) -> list[dict]:
    """Apply explicitly allowlisted case_data restart transitions before read-only verify_setup."""
    allowed = set(settings.get('allowed_transitions') or ())
    if not allowed:
        return []
    setup = session.settings.setup
    transitions: list[dict] = []
    if 'steady_to_transient' in allowed:
        target = _fluent_time_value(
            settings['physics']['time_mode'],
            settings['physics'].get('transient_formulation'),
        )
        before = setup.general.solver.time.get_state()
        if before != target:
            if before != 'steady' or not target.startswith('unsteady-'):
                raise ValueError(f'invalid_steady_to_transient_transition:{before}->{target}')
            setup.general.solver.time.set_state(target)
            after = setup.general.solver.time.get_state()
            _same('restart.time_mode', target, after)
            transitions.append({'transition': 'steady_to_transient', 'before': before, 'after': after})
    if 'bc_expression_update' in allowed:
        if settings.get('named_expressions'):
            apply_named_expressions(session, settings['named_expressions'], write=True)
        updates: dict[str, dict] = {}
        for zone, cond in settings.get('conditions', {}).items():
            expr_fields = cond.get('expressions') or {}
            if not expr_fields:
                continue
            entry = {'kind': cond['kind']}
            for field in expr_fields:
                if field in cond:
                    entry[field] = cond[field]
            if len(entry) > 1:
                updates[zone] = entry
        if updates:
            transitions.extend(apply_boundary_updates(session, updates, write=True, settings=None))
    if methods is not None and transitions:
        methods.setdefault('restart_transitions', []).extend(transitions)
    return transitions


def _retain_coupled_controls(sol, controls):
    """Keep the audited pressure-based coupling through a time-mode change."""
    _setting(sol.methods.p_v_coupling.flow_scheme, 'Coupled', True, 'coupling')
    relaxation = controls['relaxation']
    for group, keys in (('p_v_controls', ('flow_courant_number', 'explicit_pressure_under_relaxation',
                                         'explicit_momentum_under_relaxation')),
                        ('under_relaxation', ('density', 'body-force', 'k', 'omega', 'turb-viscosity', 'temperature'))):
        expected = relaxation.get(group)
        if not expected:
            continue
        node = getattr(sol.controls, group)
        current = node.get_state()
        changes = {k: expected[k] for k in keys if k in expected and k in current and current[k] != expected[k]}
        if changes:
            node.set_state(changes)
            observed = node.get_state()
            for key, value in changes.items():
                _same(group + '.' + key, value, observed.get(key))


def apply_stage(session, params, *, settings=None, methods=None):
    sol = session.settings.solution
    stage_transitions: list[dict] = []
    if params.get('time_mode'):
        target_mode = params['time_mode']
        formulation = params.get('transient_formulation') or (
            (settings or {}).get('physics', {}).get('transient_formulation')
        )
        target_fluent = _fluent_time_value(target_mode, formulation)
        time_node = session.settings.setup.general.solver.time
        before = time_node.get_state()
        if before != target_fluent:
            time_node.set_state(target_fluent)
            after = time_node.get_state()
            _same('stage.time_mode', target_fluent, after)
            if before == 'steady' and target_mode == 'transient' and methods and methods.get('coupling') == 'Coupled':
                _retain_coupled_controls(sol, methods['settings_audit'][-1]['controls'])
            # SP0 can reset equation thresholds when the time formulation changes.
            if settings is not None and 'residual_criteria' in settings:
                _apply_residual_criteria(sol, settings['residual_criteria'])
            stage_transitions.append(
                {
                    'transition': 'steady_to_transient' if before == 'steady' and target_mode == 'transient' else 'time_mode_switch',
                    'before': before,
                    'after': after,
                }
            )
        if settings is not None:
            settings['physics'] = dict(settings['physics'], time_mode=target_mode)
            if formulation is not None:
                settings['physics']['transient_formulation'] = formulation
            elif target_mode == 'transient':
                settings['physics'].setdefault('transient_formulation', 'second-order-implicit')
    if params.get('boundary_updates'):
        stage_transitions.extend(apply_boundary_updates(session, params['boundary_updates'], write=True, settings=settings))
    if methods is not None and stage_transitions:
        methods.setdefault('stage_transitions', []).extend(stage_transitions)
    for name, changes in _stage_relaxation(params).items():
        group = getattr(sol.controls, name)
        if not group.is_active() or not changes.keys() <= group.get_state().keys():
            raise ValueError('unavailable_stage_relaxation')
        group.set_state(changes)
        readback = group.get_state()
        for key, value in changes.items():
            _same('stage.relaxation.'+key, value, readback[key])
    for key, group in [('equations', sol.controls.equations), ('discretization', sol.methods.discretization_scheme)]:
        values = params[key]
        if values:
            current = group.get_state()
            missing = sorted(set(values) - set(current))
            if missing:
                raise ValueError(f'unknown_{key}_keys:{missing}:available={sorted(current)}')
            if any(current.get(name) != value for name, value in values.items()):
                group.set_state(values)
            observed = group.get_state()
            for name, value in values.items():
                _same(name, value, observed[name])


@contextmanager
def iteration_transcript(session, output: Path):
    """Close the solver-owned file before reading the last row of a batch."""
    # Only the new iteration window, without connection details or launch banner.
    if output.exists():
        raise ValueError('Refusing to overwrite existing transcript')
    session.settings.file.start_transcript(file_name=str(output))
    try:
        yield
    finally:
        session.settings.file.stop_transcript()


def run_stage(session, params, output: Path, *, collect=True):
    sol = session.settings.solution
    with iteration_transcript(session, output):
        if params.get('time_step_s') is not None and params.get('num_time_steps') is not None:
            sol.run_calculation.transient_controls.time_step_size.set_state(float(params['time_step_s']))
            sol.run_calculation.dual_time_iterate(
                time_step_count=int(params['num_time_steps']),
                max_iter_per_step=int(params.get('max_iter_per_step', 20)),
            )
        else:
            sol.run_calculation.iterate(iter_count=params['iterations'])
        if not session.application_runtime.is_solution_data_available():
            raise ValueError('Solver produced no solution data')
    if collect:
        return stage_result(output, params['iterations'])


def stage_result(output: Path, limit: int):
    record = parse_fluent_trn(output)
    last = record['last_coupled_residuals'] or record['last_species_residual']
    if record['divergence_flags']:
        raise ValueError('nan_or_inf' if any('non_finite' in str(x) for x in record['divergence_flags']) else 'divergence')
    if not last:
        raise ValueError('Missing residual history')
    # Fluent may print a pre-existing row at restart. Only a decrease in the remaining
    # iteration counter demonstrates actual work in this stage.
    row = re.compile(r'^\s*(\d+)\s+.+\s+\d+:\d+:\d+\s+(\d+)\s*$')
    stop = re.compile(r'^\s*!\s*(\d+)\s+solution is converged')
    previous = None
    remaining = limit
    converged_at = None
    with output.open(encoding='utf-8', errors='replace') as stream:
        for line in stream:
            low = line.lower()
            if 'negative cell volume' in low or 'negative volume detected' in low:
                raise ValueError('negative_cell_volume')
            if 'license lost' in low or 'license connection lost' in low:
                raise ValueError('license_lost')
            if match := stop.match(line):
                converged_at = int(match[1])
            if match := row.match(line):
                index, left = map(int, match.groups())
                if (left < 0 or remaining - left not in (0, 1)
                        or (previous is not None and index - previous != remaining - left)):
                    raise ValueError('Inconsistent Fluent iteration progress')
                previous, remaining = index, left
    completed = limit - remaining
    converged = previous is not None and previous == converged_at
    if previous != last['iter'] or completed <= 0 or (remaining and not converged):
        raise ValueError('Incomplete iteration history without verified convergence')
    return {'completed': completed, 'initial_iteration': previous - completed, 'last': last,
            'stop': 'converged' if converged else 'iteration_limit', 'pathology': record['pathology_warnings']}


def surface_fluxes(session, settings):
    with surface_reports(session, settings) as sample:
        return sample()


@contextmanager
def surface_reports(session, settings):
    """Reuse native definitions inside one Saga segment. Remove before any case export."""
    if 'regional' in settings:
        from .regional_reports import regional_reports
        with regional_reports(session, settings['regional']) as sample:
            yield sample
        return
    reports = session.settings.solution.report_definitions
    mapping = {}
    created = []
    energy = settings['physics']['energy']
    scale = settings['planar']['integral_scale'] if 'planar' in settings else 1.
    try:
        for zone, bc in settings['conditions'].items():
            if bc['kind'] in ('symmetry', 'axis'):
                continue
            if energy:
                key = f'omp_heat_{len(mapping)}'
                if key in reports.flux.get_object_names():
                    raise ValueError(f'Existing report conflict: {key}')
                report = reports.flux.create(key)
                created.append((reports.flux, key))
                _setting(report.report_type, 'flux-heattransfer', True, zone + '.report_type')
                report.boundaries.set_state([zone])
                mapping[key] = (zone, 'heat_rate_w', None)
            if bc['kind'] == 'wall':
                continue
            fields = [('mass_flow_kg_s', None)]
            for target, label in settings.get('extra_reports', ()):
                if zone == target:
                    fields.append((label, {'pressure_pa': 'pressure', 'speed_m_s': 'velocity-magnitude'}[label]))
            if energy:
                fields.append(('temperature_k', 'temperature'))
            fields.extend(('fractions', name) for name in settings['material'].get('species', []))
            for label, field in fields:
                key = f'omp_surface_{len(mapping)}'
                if key in reports.surface.get_object_names():
                    raise ValueError(f'Existing report conflict: {key}')
                report = reports.surface.create(key)
                created.append((reports.surface, key))
                report.report_type.set_state('surface-massavg' if field else 'surface-massflowrate')
                if field:
                    report.field.set_state(field)
                report.surface_names.set_state([zone])
                mapping[key] = (zone, label, field)
        names = list(mapping)

        def sample():
            values = {}
            for row in reports.compute(report_defs=names):
                values.update(row)
            result = {}
            for key, (zone, label, field) in mapping.items():
                if key not in values or not len(values[key]) or values[key][0] is None:
                    raise LookupError('missing_surface_sample')
                value = float(values[key][0])
                if label in ('mass_flow_kg_s', 'heat_rate_w'):
                    value *= scale
                if not math.isfinite(value):
                    raise ValueError('nan_or_inf')
                entry = result.setdefault(zone, {'fractions': {}})
                if label == 'fractions':
                    entry[label][field] = value
                else:
                    entry[label] = value
            return result

        yield sample
    finally:
        for group, key in reversed(created):
            del group[key]

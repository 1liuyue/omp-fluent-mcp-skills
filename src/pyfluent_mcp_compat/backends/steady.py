"""Version-local Settings adapter for frozen steady-flow operations."""
from __future__ import annotations

from contextlib import contextmanager
import math
import re
from pathlib import Path

from omp_platform.post import parse_fluent_trn


def _same(key, expected, actual):
    if type(expected) in (int, float):
        matches = type(actual) in (float, int) and math.isclose(expected, actual, rel_tol=1e-7, abs_tol=1e-12)
    else:
        matches = type(expected) is type(actual) and expected == actual
    if not matches:
        raise ValueError(f'{key}: expected {expected!r}, observed {actual!r}')


def _setting(node, expected, write, key):
    actual = node.get_state()
    if write and actual != expected:
        node.set_state(expected)
        actual = node.get_state()
    _same(key, expected, actual)
    return actual


def _choice(node, label, write, key):
    def canonical(value):
        return re.sub('[^a-z0-9]', '', value.lower())
    allowed = [v for v in node.allowed_values() if canonical(v) == canonical(label)]
    if len(allowed) != 1:
        raise ValueError(f'{key}: unavailable or ambiguous selector {label}')
    return _setting(node, allowed[0], write, key)


def inlet_mode(momentum, kind, zone, *, write):
    """Only the absolute, boundary-normal scalar modes have a v2 contract."""
    if kind == 'velocity-inlet':
        selectors = {'velocity_specification_method': 'Magnitude, Normal to Boundary'}
    elif kind == 'mass-flow-inlet':
        selectors = {'mass_flow_specification': 'Mass Flow Rate', 'direction_specification': 'Normal to Boundary'}
    else:
        raise ValueError(f'{zone}: not a supported inlet')
    selectors['reference_frame'] = 'Absolute'
    return {key: _choice(getattr(momentum, key), label, write, zone + '.' + key)
            for key, label in selectors.items()}


def configure_flow(session, settings, *, write):
    """Use exactly the same queries for post-setup, hot restart and final reload."""
    setup = session.settings.setup
    snapshot = {}

    def observe(node, value, key):
        snapshot[key] = _setting(node, value, write, key)

    def constant(node, value, key):
        observe(node.option, 'constant', key + '.option')
        observe(node.value, value, key)

    physics, mat = settings['physics'], settings['material']
    cells = setup.cell_zone_conditions
    _same('fluid regions', sorted(settings['regions']), sorted(cells.fluid.get_object_names()))
    _same('solid regions', [], list(cells.solid.get_object_names()))
    if 'planar' in settings:
        planar = settings['planar']
        snapshot['two_dim_space'] = _choice(setup.general.solver.two_dim_space, 'planar', False, 'two_dim_space')
        snapshot['reference_depth_m'] = _setting(setup.reference_values.depth, planar['reference_depth_m'], False, 'reference_depth_m')
    species = mat.get('species', [])
    _flow_models(setup, physics, species, observe)
    name = mat['name']
    if species:
        fluid = setup.materials.mixture[name]
        observe(fluid.density.option, mat['density_law'], 'density_law')
        observe(fluid.mass_diffusivity.option, 'constant-dilute-appx', 'diffusivity.option')
        observe(fluid.mass_diffusivity.value, mat['diffusivity_m2_s'], 'diffusivity_m2_s')
        if 'turbulent_schmidt' in physics:
            # SP0's Settings turbulent_schmidt selector is a UDF name, not the coefficient.
            _same('Schmidt UDF', 'none', session.rp_vars('udf/viscous/schmidt-fcn').strip('"'))
            value = physics['turbulent_schmidt']
            if write:
                session.rp_vars('species/sct', value)
            _same('species/sct', value, session.rp_vars('species/sct'))
    else:
        fluids = setup.materials.fluid
        if write and name not in fluids.get_object_names():
            fluids.create(name)
        fluid = fluids[name]
        constant(fluid.density, mat['density_kg_m3'], 'density_kg_m3')
    constant(fluid.viscosity, mat['viscosity_pa_s'], 'viscosity_pa_s')
    observe(setup.models.energy.enabled, physics['energy'], 'energy')
    if physics['energy']:
        constant(fluid.specific_heat, mat['specific_heat_j_kg_k'], 'specific_heat_j_kg_k')
        constant(fluid.thermal_conductivity, mat['thermal_conductivity_w_m_k'], 'thermal_conductivity_w_m_k')
    for zone in settings['regions']:
        observe(cells.fluid[zone].general.material, name, f'{zone}.material')
    _flow_boundaries(setup, physics, settings['conditions'], species, write, observe, snapshot)
    return snapshot


def _flow_models(setup, physics, species, observe):
    model = physics['turbulence']
    visc = setup.models.viscous
    observe(setup.general.solver.type, physics['solver'], 'solver')
    observe(setup.general.solver.time, physics['time_mode'], 'time')
    observe(setup.general.operating_conditions.operating_pressure, physics['operating_pressure_pa'], 'operating_pressure_pa')
    observe(visc.model, {'sst-k-omega': 'k-omega', 'k-epsilon-realizable': 'k-epsilon'}.get(model, model), 'turbulence')
    if model == 'sst-k-omega':
        observe(visc.k_omega_model, 'sst', 'k_omega_model')
    elif model == 'k-epsilon-realizable':
        observe(visc.k_epsilon_model, 'realizable', 'k_epsilon_model')
        if physics.get('enhanced_wall'):
            wall = visc.near_wall_treatment.wall_treatment
            choices = [v for v in wall.allowed_values() if 'enhanced' in v.lower()]
            if len(choices) != 1:
                raise ValueError(f'ambiguous enhanced wall treatment: {wall.allowed_values()}')
            observe(wall, choices[0], 'enhanced_wall')
    observe(setup.models.species.model.option, 'species-transport' if species else 'off', 'species')


def _flow_boundaries(setup, physics, conditions, species, write, observe, snapshot):
    groups = {}
    for zone, condition in conditions.items():
        kind = condition['kind']
        if kind not in groups:
            group = getattr(setup.boundary_conditions, kind.replace('-', '_'))
            groups[kind] = group, set(group.get_object_names())
        group, names = groups[kind]
        if zone not in names:
            raise ValueError(f'{zone}: missing {kind} boundary')
        snapshot[zone + '.kind'] = kind
        bc = group[zone]
        if kind == 'symmetry':
            continue
        if kind == 'wall':
            observe(bc.momentum.shear_condition, 'No Slip', zone + '.shear')
            if 'heat_flux_w_m2' in condition:
                snapshot[zone + '.thermal_condition'] = _choice(bc.thermal.thermal_condition, 'heat flux', write, zone)
                observe(bc.thermal.heat_flux.value, condition['heat_flux_w_m2'], zone + '.heat_flux_w_m2')
            continue
        outlet = kind == 'pressure-outlet'
        if not outlet:
            snapshot[zone + '.selectors'] = inlet_mode(bc.momentum, kind, zone, write=write)
        if physics['energy']:
            temperature = {'velocity-inlet': 'temperature', 'mass-flow-inlet': 'total_temperature',
                           'pressure-outlet': 'backflow_total_temperature'}[kind]
            observe(getattr(bc.thermal, temperature).value, condition['temperature_k'], zone + '.temperature_k')
        field, attr = {'velocity-inlet': ('velocity_m_s', 'velocity'),
                       'mass-flow-inlet': ('mass_flow_kg_s', 'mass_flow_rate'),
                       'pressure-outlet': ('gauge_pressure_pa', 'gauge_pressure')}[kind]
        observe(getattr(bc.momentum, attr).value, condition[field], zone + '.' + field)
        if 'turbulence_intensity' in condition:
            turb = bc.turbulence
            selector = turb.turbulence_specification
            options = [v for v in selector.allowed_values() if 'intensity' in v.lower() and 'viscosity' in v.lower()]
            if len(options) != 1:
                raise ValueError(f'{zone}: turbulence intensity/viscosity method ambiguous')
            observe(selector, options[0], zone + '.turbulence')
            prefix = 'backflow_' if outlet else ''
            for param, key in [('turbulent_intensity', 'turbulence_intensity'), ('turbulent_viscosity_ratio', 'viscosity_ratio')]:
                observe(getattr(turb, prefix + param), condition[key], zone + '.' + key)
        if species:
            fractions = bc.species.backflow_species_mass_fraction if outlet else bc.species.species_mass_fraction
            _same(zone + '.transported_species', species[:-1], list(fractions.get_object_names()))
            for sp in species[:-1]:
                observe(fractions[sp].value, condition['mass_fractions'][sp], zone + '.fraction.' + sp)


def numerics(session, params):
    sol = session.settings.solution
    basis = None
    if 'residual_scaling' in params:
        basis = dict(scaling=params['residual_scaling'], normalize=params['normalize_residuals'])
        # Never reinterpret an imported case's normalization history by changing its scaling.
        verify_residual_basis(sol.monitor.residual.options.get_state(), basis)
    if 'coupling' in params:
        _setting(sol.methods.p_v_coupling.flow_scheme, params['coupling'], True, 'coupling')
    for name, criterion in params['residual_criteria'].items():
        _setting(sol.monitor.residual.equations[name].absolute_criteria, criterion, True, name)
    return read_controls(session, basis)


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
    if 'regional' in settings:
        from .regional import _settings
        snapshot = _settings(session, settings, settings['regional']['dimension'], None, write=False)
        if snapshot != methods['regional_settings']:
            raise ValueError('regional_settings_drift:' + phase)
    else:
        snapshot = configure_flow(session, settings, write=False)
    observed = read_controls(session, settings.get('residual_basis'))
    if 'residual_basis' in settings:
        verify_residual_criteria(observed['residual_criteria'], settings['residual_criteria'])
    species = settings.get('material', {}).get('species')
    visc = session.settings.setup.models.viscous
    model = settings['physics'].get('turbulence')
    wall = visc.near_wall_treatment.wall_treatment.get_state() if model=='k-epsilon-realizable' else None
    observed['wall_treatment'] = wall
    if species:
        mixture = session.settings.setup.materials.mixture[settings['material']['name']]
        _same('species order', species, list(mixture.species.volumetric.get_state()))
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


def check_controls(expected, observed, methods, phase, params, final):
    if params:
        for key in ('equations','discretization'):
            if params[key]:
                expected[key].update(params[key])
        if params.get('relaxation'):
            expected['relaxation']['under_relaxation'].update(params['relaxation'])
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
        raise ValueError('first_order_final_not_allowed')


def apply_stage(session, params):
    sol = session.settings.solution
    if params.get('relaxation'):
        group = sol.controls.under_relaxation
        if not group.is_active() or not params['relaxation'].keys() <= group.get_state().keys():
            raise ValueError('unavailable_stage_relaxation')
        group.set_state(params['relaxation'])
        readback = group.get_state()
        for key, value in params['relaxation'].items():
            _same('stage.relaxation.'+key, value, readback[key])
    for key, group in [('equations', sol.controls.equations), ('discretization', sol.methods.discretization_scheme)]:
        values = params[key]
        if values:
            if any(group.get_state().get(name) != value for name, value in values.items()):
                group.set_state(values)
            observed = group.get_state()
            for name, value in values.items():
                _same(name, value, observed[name])


def run_stage(session, params, output: Path, *, collect=True):
    sol = session.settings.solution
    # Only the new iteration window, without connection details or launch banner.
    if output.exists():
        raise ValueError('Refusing to overwrite existing transcript')
    session.transcript.start(file_name=str(output), write_to_stdout=False)
    try:
        sol.run_calculation.iterate(iter_count=params['iterations'])
        if not session.application_runtime.is_solution_data_available():
            raise ValueError('Solver produced no solution data')
    finally:
        session.transcript.stop()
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
            if bc['kind'] == 'symmetry':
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

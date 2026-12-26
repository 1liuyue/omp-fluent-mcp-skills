"""Read-only SP0 multiphase metadata, with no interactive command prompts."""
from __future__ import annotations

import re

from .vof_cutoff import reported_limits


def corroborate_materials(binding, saved, runtime):
    """An inactive material selector needs independent zone and domain evidence."""
    import math

    zones = saved['saved_zones']
    domains = saved['phase_domains']
    live = binding['phase_materials']
    if not (binding['properties_match'] and binding['order']['matches_spec'] is True
            and saved['phase_fields']['properties_match'] and saved['material_names_match']
            and all(zones[k] for k in ('complete', 'matches_spec', 'matches_domains', 'matches_regions'))
            and runtime.get('phase_domains') == domains and live.keys() == zones['materials'].keys()):
        return False
    total = 0
    for zone, row in live.items():
        cells = runtime.get('native_fields:' + zone, {}).get('cells')
        if type(cells) is not int or cells <= 0 or row.keys() != domains.keys():
            return False
        total += cells
        for phase, name in row.items():
            if name is None:
                if runtime.get(f'material_active:{zone}:{phase}') is not False:
                    return False
            elif name != zones['materials'][zone][phase]:
                return False
            sample = runtime.get(f'phase_fields:{zone}:{phase}', {})
            for key, prop in [('SV_DENSITY', 'density_kg_m3'), ('SV_MU_LAM', 'viscosity_pa_s')]:
                target = binding['properties'][phase][prop]['expected']
                values = sample.get(key, {})
                if type(values.get('cells')) is not int or values['cells'] != cells or any(
                        type(values.get(k)) not in (int, float)
                        or not math.isclose(values[k], target, rel_tol=1.e-7, abs_tol=0.)
                        for k in ('minimum', 'maximum')):
                    return False
    return total == saved['phase_fields']['cells']


def _phase_sample(session, phase, zone, fractions):
    """Read only named phase fields. Never substitute mixture values for a missing phase."""
    import numpy as np

    variables = session.fields.solution_variable_info.get_variables_info(zone_names=[zone], domain_name=phase)
    names = set(variables.solution_variables)
    sample = {}
    for key in ('SV_DENSITY', 'SV_MU_LAM', 'SV_VOF'):
        if key not in names:
            continue
        data = session.fields.solution_variable_data.get_data(variable_name=key, zone_names=[zone], domain_name=phase)
        values = np.asarray(data[zone], dtype=float)
        if not values.size or values.ndim != 1 or not np.isfinite(values).all():
            raise ValueError('vof_invalid_phase_field')
        if key == 'SV_VOF':
            fractions[phase] = values
        sample[key] = dict(cells=len(values), minimum=float(values.min()), maximum=float(values.max()))
    return sample


def _live_domains(session):
    from ..vof_native import _domains

    return _domains(session.rp_vars('domains'))


def _fraction_check(fractions, count, peak):
    """Check pointwise complementarity in a single zone's native ordering."""
    import numpy as np

    if len(fractions) != 2 or any(a.shape != (count,) or not np.isfinite(a).all() for a in fractions.values()):
        raise ValueError('vof_incomplete_native_fractions')
    a, b = fractions.values()
    error = float(np.max(np.abs(a + b - 1.)))
    bounds = min(a.min(), b.min()) >= 0 and max(a.max(), b.max()) <= 1
    return dict(cells=count, max_abs_closure_error=error, within_bounds=bool(bounds),
                within_tolerance=bool(bounds and error <= 1.e-7),
                fractions_at_peak_speed={name: float(v[peak]) for name, v in fractions.items()})


def _zone_sample(session, zone, fractions=None):
    """Read mixture fields in corresponding native cell order, without exporting solver files."""
    import numpy as np

    def field(key):
        data = session.fields.solution_variable_data.get_data(
            variable_name=key, zone_names=[zone], domain_name='mixture')
        values = np.asarray(data[zone], dtype=float)
        if not values.size or not np.isfinite(values).all():
            raise ValueError('vof_invalid_native_field')
        return values

    points = field('SV_CENTROID').reshape(-1, 3)
    p = field('SV_P')
    velocity = [field(key) for key in ('SV_U', 'SV_V', 'SV_W')]
    if any(v.shape != (len(points),) for v in [p, *velocity]):
        raise ValueError('vof_native_field_size')
    speed = np.hypot(np.hypot(*velocity[:2]), velocity[2])
    if not np.isfinite(speed).all():
        raise ValueError('vof_native_speed_nonfinite')
    peak = int(speed.argmax())
    result = dict(cells=len(points), min_m=points.min(axis=0).tolist(), max_m=points.max(axis=0).tolist(),
                  pressure_range_pa=[float(p.min()), float(p.max())], peak_speed_m_s=float(speed[peak]),
                  peak_speed_location_m=points[peak].tolist(), pressure_at_peak_speed_pa=float(p[peak]))
    if fractions is not None:
        result['fraction_check'] = _fraction_check(fractions, len(points), peak)
    return result


def inspect_vof_runtime(session, directory, *, spec=None):
    observed = {}

    def read(key, fn):
        try:
            observed[key] = fn()
        except Exception as exc:
            observed.setdefault('unavailable', {})[key] = type(exc).__name__

    sol = session.settings.solution
    report = session.settings.results.report
    if spec is not None:
        setup = session.settings.setup
        read('density_method', lambda: setup.general.operating_conditions.operating_density.method.get_state())
        read('density_method_code', lambda: session.rp_vars('mp/operating-density/method'))
        read('operating_density_kg_m3', lambda: session.rp_vars('operating-density'))
        read('gravity_m_s2', lambda: setup.general.operating_conditions.gravity.components.get_state())
        read('patch_variables', lambda: sol.initialization.patch.calculate_patch.variable.allowed_values())
        read('patch_domains', lambda: sol.initialization.patch.calculate_patch.domain.allowed_values())
        read('phase_domains', lambda: _live_domains(session))
        from .vof_binding import _active
        from .vof_monitors import monitors
        if spec.get('measurements'):
            read('existing_reports', lambda: monitors(session, spec, lambda: None, write=False))
        for zone in spec['region_bindings'].values():
            fractions = {}
            for phase in (spec['vof']['primary'], spec['vof']['secondary']):
                read(f'phase_fields:{zone}:{phase}', lambda z=zone, p=phase, f=fractions: _phase_sample(session, p, z, f))
                read(f'material_active:{zone}:{phase}', lambda z=zone, p=phase: _active(
                    setup.cell_zone_conditions.fluid[z].phase[p].general.material))
            read('frame_motion:' + zone, lambda z=zone: setup.cell_zone_conditions.fluid[z].phase[
                'mixture'].reference_frame.frame_motion.get_state())
            read('native_fields:' + zone, lambda z=zone, f=fractions: _zone_sample(session, z, f))
        for name, item in spec['boundaries'].items():
            if item['kind'] == 'wall':
                zone = spec['bindings'][name]['zone']
                read('wall_motion:' + zone, lambda z=zone: setup.boundary_conditions.wall[z].phase[
                    'mixture'].momentum.wall_motion.get_state())
    read('defaults', lambda: sorted(sol.initialization.defaults.get_object_names()))
    read('local_turbulence', lambda: session.rp_vars('mp/turb/local-init?'))
    read('viscosity_limit', lambda: session.rp_vars('turb-viscosity/max-limit'))
    read('phasic_integrals', lambda: report.phasic_integrals_enabled.get_state())
    read('volume_fraction_menu', lambda: [k for k in dir(
        session.tui.define.models.multiphase.volume_fraction_parameters) if not k.startswith('_')])
    read('summary_options', lambda: report.multiphase_summary.verbosity_option.allowed_values())
    read('summary_default', lambda: report.multiphase_summary.verbosity_option.get_state())
    options = observed.get('summary_options') or []
    option = next((k for k in options if str(k).lower() in {'all', 'detailed', 'verbose', 'high', 'full'}), None)
    if not option:
        option = next(iter(options), None)
    output = directory / 'multiphase-summary.txt'
    if option and not output.exists():
        # A client streaming callback can keep the temporary file open on Windows.
        # Close the solver-owned transcript before reading it and retiring the workspace.
        from .steady import iteration_transcript
        with iteration_transcript(session, output):
            read('summary_done', lambda: report.multiphase_summary(verbosity_option=option) is not False)
        if output.is_file():
            lines = output.read_text(encoding='utf-8', errors='replace').splitlines()
            observed['reported_limits'] = reported_limits('\n'.join(lines))
            observed['cutoff_lines'] = [line[:145] for line in lines if re.search(
                r'cut[ -]?off|low[ -]?limit|volume fraction formulation', line, re.I) and not re.search(
                    r'[\\/]|password|server.info|credential|token', line, re.I)][:12]
    return observed

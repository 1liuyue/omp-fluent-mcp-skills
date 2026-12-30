"""Steady Fluent observations and guarded solver operations."""
from __future__ import annotations

from contextlib import contextmanager
import math

from .shared_boundaries import same_value as _same, setting_node as _setting

from omp_platform.tx.monitoring import MonitorIO


def _residual_switches(session, names):
    """Read the live solver flags, distinguishing a disabled check from a disabled monitor."""
    equations = session.settings.solution.monitor.residual.equations
    flags = {}
    for name in names:
        eq = equations[name]
        if eq.monitor.get_state() is not True:
            raise ValueError('unmonitored_equation:' + name)
        flag = eq.check_convergence.get_state()
        if type(flag) is not bool:
            raise ValueError('unknown_residual_check:' + name)
        flags[name] = flag
    return flags


def _restore_fluent_early_stop(session, suppressed: list[str], check_owner) -> None:
    """Try every affected equation, even if another setter fails."""
    if not suppressed:
        return
    eqs = session.settings.solution.monitor.residual.equations
    failure = None
    for name in suppressed:
        check_owner()
        try:
            eqs[name].check_convergence.set_state(True)
        except Exception as exc:
            if failure is None:
                failure = exc
    if failure is not None:
        raise RuntimeError('native_residual_restore_failed') from failure
    if not all(_residual_switches(session, suppressed).values()):
        raise ValueError('native_residual_restore_unverified')


def _suppress_fluent_early_stop(session, equation_names, control) -> list[str]:
    """Select only the checks that were enabled. Roll back even a setter that raises after writing."""
    before = _residual_switches(session, equation_names)
    if not before:
        raise ValueError('missing_monitored_equations')
    eqs = session.settings.solution.monitor.residual.equations
    changed = []
    try:
        for name, enabled in before.items():
            if enabled:
                control()
                changed.append(name)
                eqs[name].check_convergence.set_state(False)
        if any(_residual_switches(session, before).values()):
            raise ValueError('native_residual_suppression_unverified')
    except BaseException as primary:
        try:
            _restore_fluent_early_stop(session, changed, control.check_owner)
        except Exception as cleanup:
            # Preserve the hard stop or crash for Saga classification.
            raise primary from cleanup
        raise
    return changed


def monitor_fluxes(driver, settings, balances, extra, control):
    """Read identical zone quantities during each segment and after cold reload."""
    spec = driver.spec
    fluxes = {}
    for role, bc in spec["expanded_boundaries"].items():
        zone = bc["zone"]
        row = fluxes.setdefault(zone, {})
        for clause, key in (("mass", "mass_flow_kg_s"), ("energy", "heat_rate_w")):
            rates = balances.get(clause, {}).get("fluxes", {})
            if role in rates:
                row[key] = rates[role]
        if "mass_flow_kg_s" in row:
            if settings["physics"]["energy"]:
                row["temperature_k"] = driver.report("surface", "surface-massavg", [zone], control, "temperature")
            if species := settings["material"].get("species"):
                row["fractions"] = {name: driver.report("surface", "surface-massavg",
                                           [zone], control, name) for name in species}
    for zone, field in extra:
        selector = {"pressure_pa": "pressure", "speed_m_s": "velocity-magnitude"}[field]
        fluxes[zone][field] = driver.report("surface", "surface-areaavg", [zone], control, selector)
    return {zone: row for zone, row in fluxes.items() if row}


def monitored_stage(session, settings, index, control, methods, stages, *, driver=None, verify=None):
    from omp_platform.post.trn_parser import stage_result
    from ..fluent242.adapter import iteration_transcript

    @contextmanager
    def reports(extra, measurements):
        def observe():
            if driver is None:
                raise ValueError("missing_v4_monitor_driver")
            balances = driver.boundary_rates(control)
            fluxes = monitor_fluxes(driver, settings, balances, extra, control)
            values = {name: driver.observe(spec["observations"][name], control) for name in measurements}
            return fluxes, values
        yield observe

    def iterate(count, transcript):
        with iteration_transcript(session, transcript, guard=control):
            control()
            session.settings.solution.run_calculation.iterate(iter_count=count)

    io = MonitorIO(
        suppress=lambda names: _suppress_fluent_early_stop(session, names, control),
        restore=lambda names: _restore_fluent_early_stop(session, names, control.check_owner),
        reports=reports, iterate=iterate, result=stage_result,
        verify=lambda phase, final: verify(),
    )
    return control.monitor(index, settings, methods, stages, io)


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


def dual_time_batch(calculation, dt, steps, max_iter, guard):
    node = calculation.transient_controls.time_step_size
    guard()
    node.set_state(dt)
    actual = node.get_state()
    _same('time_step_size', dt, actual)
    guard()
    calculation.dual_time_iterate(time_step_count=steps, max_iter_per_step=max_iter)
    return actual


@contextmanager
def surface_reports(session, settings, *, guard):
    """Reuse native definitions inside one Saga segment. Remove before any case export."""
    from ..fluent242.adapter import report_values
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
                guard()
                report = reports.flux.create(key)
                created.append((reports.flux, key))
                _setting(report.report_type, 'flux-heattransfer', guard, zone + '.report_type')
                _setting(report.boundaries, [zone], guard, zone + '.boundaries')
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
                guard()
                report = reports.surface.create(key)
                created.append((reports.surface, key))
                kind = 'surface-massavg' if field else 'surface-massflowrate'
                _setting(report.report_type, kind, guard, zone + '.report_type')
                if field:
                    _setting(report.field, field, guard, zone + '.field')
                _setting(report.surface_names, [zone], guard, zone + '.surface_names')
                mapping[key] = (zone, label, field)
        names = list(mapping)

        def sample():
            values = report_values(reports, names)
            result = {}
            for key, (zone, label, field) in mapping.items():
                raw = values.get(key)
                if not isinstance(raw, (list, tuple)) or not raw or type(raw[0]) not in (float, int):
                    raise LookupError('missing_surface_sample')
                value = float(raw[0])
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
            guard.check_owner()
            del group[key]

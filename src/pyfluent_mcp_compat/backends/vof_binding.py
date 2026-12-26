"""Two-phase VOF observations. A domain ID, a display name and a phase index are different."""
from __future__ import annotations

import math


def phase_order(config, names, equations, solve_all, outlet_activity=None):
    """Require two independent active indicators. Saved equations alone are diagnostic hints."""
    labels = set(names)
    equations = [key for key in equations if isinstance(key, str) and key.startswith('vf-')]
    result = dict(state='undetermined', residuals=equations, solve_all=solve_all if type(solve_all) is bool else None,
                  outlet_activity=outlet_activity, roles=None, matches_spec=None)
    if len(labels) != 2 or len(names) != 2 or solve_all is not False:
        return result
    residual_phase = equations[0][3:] if len(equations) == 1 else None
    if residual_phase not in labels:
        return result
    result['residual_secondary'] = residual_phase
    if outlet_activity is None:
        return result
    if set(outlet_activity) != labels or any(type(v) is not bool for v in outlet_activity.values()):
        return result
    active = [k for k, v in outlet_activity.items() if v]
    if len(active) != 1:
        return result
    if active[0] != residual_phase:
        return dict(result, state='conflict')
    primary, = labels - {residual_phase}
    roles = dict(primary=primary, secondary=residual_phase)
    return dict(result, state='corroborated', roles=roles, matches_spec=all(config[k] == v for k, v in roles.items()))


def _read(getter):
    try:
        return getter()
    except (AttributeError, KeyError, ValueError, RuntimeError, TypeError, IndexError):
        return None


def _active(node):
    # PyFluent is_active() defaults to True if the server omitted the attribute.
    state = node.get_attr('active?') if hasattr(node, 'get_attr') else node.is_active()
    return state if type(state) is bool else None


def _observe_phase(outlet, name):
    mp = outlet.phase[name].multiphase
    if _read(lambda: _active(mp)) is False:
        return dict(active=False, group_active=False)
    method = _read(lambda: _active(mp.volume_frac_spec_method))
    backflow = _read(lambda: _active(mp.backflow_volume_fraction))
    result = dict(method_active=method, backflow_active=backflow)
    if method is True:
        result['method'] = _read(lambda: mp.volume_frac_spec_method.get_state())
    if backflow is True:
        node = mp.backflow_volume_fraction
        result['option'] = _read(lambda: node.option.get_state())
        value = _read(lambda: node.value.get_state() if _active(node.value) else None)
        if type(value) in (float, int) and 0 <= value <= 1:
            result['value'] = value
    # Inactive method with active backflow is ambiguous. An absent phase is never evidence of inactivity.
    if ((method is True and isinstance(result.get('method'), str) and result['method'])
            or (method is None and backflow is True and result.get('option') is not None)):
        result['active'] = True
    elif method is False and backflow is False:
        result['active'] = False
    else:
        result['active'] = None
    return result


def backflow_composition(config, order, conditions):
    """Compare physical fractions by name, independently of the required solver phase order."""
    roles = order.get('roles')
    if (order.get('state') != 'corroborated' or not roles or
            set(roles.values()) != {config['primary'], config['secondary']}):
        return None
    secondary = conditions.get(roles['secondary'], {})
    value = secondary.get('value')
    if (secondary.get('active') is not True or secondary.get('method') != 'Backflow Volume Fraction'
            or secondary.get('option') not in ('value', 'constant') or type(value) not in (int, float)
            or not 0 <= value <= 1):
        return None
    fractions = {roles['secondary']: value, roles['primary']: 1. - value}
    matched = math.isclose(fractions[config['primary']], config['primary_backflow_fraction'],
                           rel_tol=1.e-7, abs_tol=1.e-12)
    return dict(fractions=fractions, matches_spec=matched)


def _material_values(setup, name, expected):
    material = _read(lambda: setup.materials.fluid[name])
    result = {}
    for key, attr in [('density_kg_m3', 'density'), ('viscosity_pa_s', 'viscosity')]:
        prop = _read(lambda: getattr(material, attr))
        option = _read(lambda: prop.option.get_state())
        value = _read(lambda: prop.value.get_state()) if option == 'constant' else None
        valid = type(value) in (int, float) and math.isfinite(value) and value > 0
        target = expected[key]
        result[key] = dict(option=option, value=value if valid else None, expected=target,
                           matches=valid and math.isclose(value, target, rel_tol=1.e-7, abs_tol=0.))
    return result


def inspect_phase_binding(session, spec):
    """Read the vent, per-zone materials and the residual equations of a loaded VOF case."""
    setup = session.settings.setup
    if setup.models.multiphase.models.get_state() != 'vof':
        raise ValueError('vof_required_for_phase_binding')
    config = spec['vof']
    names = [config['primary'], config['secondary']]
    expected = {name: spec['materials'][name]['name'] for name in names}
    vent = spec['bindings'][config['vent']]['zone']
    cells = setup.cell_zone_conditions.fluid
    zones = _read(cells.get_object_names)
    count = _read(lambda: setup.models.multiphase.number_of_phases.get_state())
    materials = {}
    for zone in sorted(spec['region_bindings'].values()):
        if not zones or zone not in zones:
            continue
        group = _read(lambda: cells[zone].phase)
        labels = _read(lambda: group.get_object_names())
        if not labels or not set(names).issubset(labels):
            continue
        materials[zone] = {}
        for name in names:
            def read_material():
                node = group[name].general.material
                return node.get_state() if _active(node) else None
            materials[zone][name] = _read(read_material)
    outlet = _read(lambda: setup.boundary_conditions.pressure_outlet[vent])
    available = _read(lambda: outlet.phase.get_object_names())
    conditions = {n: _observe_phase(outlet, n) for n in names if available and n in available}
    equations = _read(lambda: session.settings.solution.monitor.residual.equations.get_object_names())
    if not equations:
        equations = _read(lambda: list(session.settings.solution.monitor.residual.equations.get_state().keys()))
    solve_all = _read(lambda: session.rp_vars('mp/phase-continuity/n-phase?'))
    activity = {k: v['active'] for k, v in conditions.items()}
    order = phase_order(config, names if type(count) is int and count == 2 else [], equations or [], solve_all, activity)
    matched = (bool(zones) and set(zones) == set(spec['region_bindings'].values()) == set(materials)
               and all(v == expected for v in materials.values()))
    properties = {k: _material_values(setup, v, spec['materials'][k]) for k, v in expected.items()}
    properties_match = all(p['matches'] for by_property in properties.values() for p in by_property.values())
    composition = backflow_composition(config, order, conditions)
    backflow = composition is not None and composition['matches_spec']
    return dict(order=order, phase_count=count, phase_materials=materials, material_names_match=matched,
                vent=vent, outlet_phases=available, outlet_conditions=conditions, backflow_matches=backflow,
                composition=composition, properties=properties, properties_match=properties_match,
                binding_matches=order['matches_spec'] is True and matched and properties_match and backflow)

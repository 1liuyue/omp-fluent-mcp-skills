"""Native VOF measurement reports. Preserve the phase in every mass-flow query."""
from __future__ import annotations

import math

from .measurements import compute_reports, configure_measurements
from .shared_boundaries import setting_node


def _define(session, family, kind, name, zone, write, *, phase=None, field=None):
    objects = getattr(session.settings.solution.report_definitions, family)
    if write:
        if name in objects.get_object_names():
            raise ValueError('vof_report_conflict:' + name)
        objects.create(name)
    node = objects[name]
    if kind not in node.report_type.allowed_values():
        raise ValueError(f'vof_report_kind:{kind}:{node.report_type.allowed_values()}')
    setting_node(node.report_type, kind, write, name)
    if phase is not None:
        if not node.phase.is_active() or phase not in node.phase.allowed_values():
            raise ValueError(f'vof_report_phase:{name}:{phase}:{node.phase.is_active()}')
        setting_node(node.phase, phase, write, name + '.phase')
    if field:
        setting_node(node.field, field, write, name + '.field')
    target = node.surface_names if family == 'surface' else node.cell_zones
    setting_node(target, [zone], write, name + '.zones')
    if phase is not None:
        setting_node(node.phase, phase, False, name + '.phase')


def monitors(session, spec, guard, *, write, inventory_only=False):
    cfg = spec['vof']
    phases = (cfg['primary'], cfg['secondary'])
    vent = spec['bindings'][cfg['vent']]['zone']
    faces = [vent] + sorted(b['zone'] for b in spec['interface_bindings'].values())
    measurements = {} if inventory_only else spec['measurements']
    guard()
    if measurements:
        configure_measurements(session, measurements, write=write)
    names = list(measurements)
    areas, inventory, volumes, flows = {}, {}, {}, {}

    def define(*args, **kw):
        name = 'ompvof' + str(len(names))
        guard()
        _define(session, args[0], args[1], name, args[2], write, **kw)
        names.append(name)
        return name

    for key, entry in measurements.items():
        zone, = entry['zones']
        areas[key] = define('surface', 'surface-area', zone)
    for role, zone in sorted(spec['region_bindings'].items()):
        volumes[role] = define('volume', 'volume-zonevol', zone)
        inventory[role] = {p: define('volume', 'volume-average', zone, field=p + '-vof') for p in phases}
    for zone in faces:
        flows[zone] = {p: define('surface', 'surface-massflowrate', zone, phase=p)
                       for p in ('mixture', *phases)}
    raw = compute_reports(session, names)
    surface = {}
    if not inventory_only:
        positions = {m['reduction']: raw[name] for name, m in measurements.items()}
        a = [raw[name] for name in areas.values()]
        if (min(a) <= 0 or not math.isclose(min(a), max(a), rel_tol=1.e-6)
                or not positions['min'] <= positions['area_average'] <= positions['max']):
            raise ValueError('vof_invalid_surface')
        surface = dict(area_m2=a[0], position_m=positions)
    if not all(raw[v] > 0 for v in volumes.values()):
        raise ValueError('vof_empty_volume')
    return dict(**surface,
                phase_volume_m3={r: {p: raw[k] * raw[volumes[r]] for p, k in row.items()}
                                 for r, row in inventory.items()},
                mass_flow_kg_s={z: {p: raw[k] for p, k in row.items()} for z, row in flows.items()})


def phase_sample(session, settings, guard, *, write=False):
    """Use the same phase-bound report definitions at initialization and every time step."""
    reports = monitors(session, settings['regional'], guard, write=write, inventory_only=True)
    cfg = settings['vof']
    zones = reports['phase_volume_m3']
    totals = {p: math.fsum(row[p] for row in zones.values()) for p in (cfg['primary'], cfg['secondary'])}
    if any(not math.isfinite(x) or x < 0 for x in totals.values()):
        raise ValueError('vof_invalid_phase_sample')
    return dict(phase_volume_m3=totals, region_phase_volume_m3=zones), dict(mass_flow_kg_s=reports['mass_flow_kg_s'])

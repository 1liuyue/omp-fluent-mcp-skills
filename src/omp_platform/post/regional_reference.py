"""Independent, registered thermal reference checks shared by qualification and regression."""
import json
import math

import h5py
import numpy as np

from ..project.manager import verify_live_project
from ..store import RunStore
from ..tx.case_spec_ir import is_finite_number
from ..tx.spec_compiler import _unique_fields
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .cff_pair import read_cell_field
from .connectivity import zone_face_areas, zone_ranges, zone_table
from .solve_evidence import evidence_check


def _ports_or_none(spec, name):
    ports = {role: bc['kind'] for role, bc in spec['boundaries'].items()
             if bc['region'] == name and bc['kind'] not in ('wall', 'symmetry')}
    return ports


def _ports(spec, name):
    ports = {role: bc['kind'] for role, bc in spec['boundaries'].items()
             if bc['region'] == name and bc['kind'] not in ('wall', 'symmetry')}
    if len(ports) != 2:
        raise ValueError('Stream reference requires one inlet and one outlet per circuit')
    inlet, = [role for role, kind in ports.items() if kind.endswith('-inlet')]
    outlet, = [role for role, kind in ports.items() if kind == 'pressure-outlet']
    return inlet, outlet


def _metric(spec, scope, role, field, reduction, reference=None):
    matches = [key for key, m in spec['metrics'].items() if m['scope'] == scope and m['role'] == role
               and m['field'] == field and m['reduction'] == reduction and m.get('reference_role') == reference]
    if len(matches) != 1:
        raise ValueError(f'Expected one {field} target for {scope}:{role}')
    return matches[0]


def validate_reference(spec, ref):
    """A partial or geometry-only reference cannot qualify an entire thermal assembly."""
    regions, interfaces = spec['regions'], spec['interfaces']
    fluids = {k for k, r in regions.items() if r['kind'] == 'fluid'}
    if not isinstance(ref, dict) or not all(isinstance(ref.get(k), dict) for k in
            ('areas_m2', 'volumes_m3', 'source_w', 'streams', 'duty_w')):
        raise ValueError('Invalid regional reference structure')
    drag = spec.get('udf', {}).get('drag_kg_m3_s', {})
    drops = ref.get('pressure_drop_pa', {})
    if (not isinstance(drops, dict) or drops.keys() != drag.keys() or
            any(not is_finite_number(p) or p <= 0 for p in drops.values())):
        raise ValueError('Linear drag requires an independent positive pressure-drop reference per target')
    closed = fluids and not any(_ports_or_none(spec, r) for r in fluids)
    if closed and ('closed_loop_basis' not in ref or ref['closed_loop_basis'] != 'lid_driven_velocity_and_zero_outer_flux'):
        raise ValueError('Closed-loop reference requires closed_loop_basis')
    if not closed and (not interfaces and (len(regions) != 1 or not drag)):
        raise ValueError('Incomplete regional reference coverage')
    if (ref['areas_m2'].keys() != interfaces.keys() or ref['volumes_m3'].keys() != regions.keys()
            or ref['source_w'].keys() != regions.keys() or (closed and ref['streams']) or (not closed and ref['streams'].keys() != fluids) or len(fluids) > 2):
        raise ValueError('Incomplete regional reference coverage')
    order = ref['ordered_duty']
    if (not isinstance(order, list) or (order and (len(order) < 2 or len(set(order)) != len(order)))
            or set(order) & ref['duty_w'].keys() or (ref['duty_w'].keys() | set(order)) - interfaces.keys()
            or (len(fluids) < 2 and (set(order) | ref['duty_w'].keys()) != interfaces.keys())):
        raise ValueError('Incomplete interface duty reference')
    for value in [*ref['areas_m2'].values(), *ref['volumes_m3'].values(),
                  *[v for flow in ref['streams'].values() for v in (flow['mass_kg_s'],flow['inlet_k'],flow['capacity_w_k'])]]:
        if not is_finite_number(value) or value <= 0:
            raise ValueError('Invalid positive regional reference')
    if any(not is_finite_number(v) for v in [*ref['source_w'].values(), *ref['duty_w'].values()]):
        raise ValueError('Invalid reference heat rate')
    for key in ('abs_tol_w','rel_tol','outlet_tol_k'):
        if not is_finite_number(ref[key]) or ref[key] < 0:
            raise ValueError('Invalid reference tolerance: ' + key)
    if 'stream_basis' in ref and (not fluids or ref['stream_basis'] != 'uniform-cartesian-inlet-conduction'
                                  or spec['source']['dimension'] != 3 or not ref.get('cartesian_geometry')):
        raise ValueError('Unknown or incompatible benchmark stream basis')
    if closed:
        cuts = ref.get('section_rows')
        max_rel_limit = spec['tolerances'].get('closed_section_rel_tol', 1.0)
        if (not isinstance(cuts, dict) or cuts.keys() != {s['name'] for s in spec.get('closed_sections', [])}
                or any(not isinstance(row.get('throughflow_ratio'), (int, float)) or row['throughflow_ratio'] <= 0
                       or not 0.0 < row.get('balance_band', 0.1) < 1.0
                       for row in cuts.values())
                or not is_finite_number(ref.get('max_section_error', -1)) or not 0 <= ref['max_section_error'] <= max_rel_limit):
            raise ValueError('Incomplete closed-loop section reference')
        if not ref.get('metric_values'):
            raise ValueError('Closed-loop reference requires frozen metric targets')
        for key, target in ref['metric_values'].items():
            if not is_finite_number(target) or key not in spec['metrics'] and key not in spec.get('engineering', {}).get('derived', {}):
                raise ValueError('Invalid closed-loop metric target: ' + key)
        return
    for role in fluids:
        inlet, outlet = _ports(spec, role)
        fluid = spec['materials'][regions[role]['material']]
        stream = ref['streams'][role]
        if (not math.isclose(stream['capacity_w_k'], stream['mass_kg_s'] * fluid['specific_heat_j_kg_k'], rel_tol=1e-6)
                or not math.isclose(stream['inlet_k'], spec['boundaries'][inlet]['temperature_k'], abs_tol=1e-6)):
            raise ValueError('Inconsistent inlet reference: ' + role)
        _metric(spec, 'boundary', inlet, 'pressure_pa', 'area_average', outlet)
        _metric(spec, 'boundary', outlet, 'temperature_k', 'mass_weighted_average')
    for role in interfaces:
        _metric(spec, 'interface', role, 'heat_rate_w', 'integral')


def _inlet_conduction(run, spec, ref):
    """Inward Fourier flux on the benchmark's uniform orthogonal inlet cells only."""
    final = run/'solve/final'
    inlets = {key: spec['bindings'][_ports(spec, key)[0]]['zone'] for key in ref['streams']}
    with h5py.File(final/'final.dat.h5') as data:
        temperatures = read_cell_field(data['results/1/phase-1/cells/SV_T'])
    with h5py.File(final/'final.cas.h5') as case:
        mesh = case['meshes/1']
        if set(mesh['cells/zoneTopology/cellType'][:]) != {4}:
            raise ValueError('Cartesian inlet correction requires a hexahedral mesh')
        spans = zone_ranges(mesh)
        areas = zone_face_areas(mesh, inlets.values())
        cells = zone_table(mesh, 'cells', ('id', 'minId', 'maxId'))
        owners = read_cell_field(mesh['faces/c0'])
    result = {}
    for name, zone in inlets.items():
        row = cells[spec['region_bindings'][name]]
        ids = owners[spans[zone][0]]
        area = areas[zone]
        if (ids.shape != area.shape or not np.isfinite(ids).all() or (ids != np.floor(ids)).any()
                or ids.min() < row['minId'] or ids.max() > row['maxId']):
            raise ValueError('Incomplete inlet adjacency: ' + zone)
        # In each generated block all cells have the same volume; d = V_cell / (2 A_face).
        volume = ref['volumes_m3'][name] / (row['maxId'] - row['minId'] + 1)
        conductivity = spec['materials'][spec['regions'][name]['material']]['thermal_conductivity_w_m_k']
        delta = ref['streams'][name]['inlet_k'] - temperatures[ids.astype(np.int64)-1]
        heat = float(2 * conductivity * np.dot(area * area, delta) / volume)
        if not math.isfinite(heat):
            raise ValueError('Invalid inlet conduction: ' + zone)
        result[name] = heat
    return result


def compare(spec, ref, report, *, inlet_heat=None):
    """Benchmark checks in addition to (never instead of) the generic evidence gate."""
    validate_reference(spec, ref)
    checks = {}

    def check(label, observed, target, *, absolute=0., relative=0.):
        if not math.isfinite(observed) or not math.isfinite(target):
            raise ValueError('Nonfinite benchmark observation: ' + label)
        limit = max(absolute, relative * abs(target))
        checks[label] = dict(observed=observed, expected=target, tolerance=limit, ok=abs(observed-target) <= limit)

    def positive(label, observed):
        if not math.isfinite(observed):
            raise ValueError('Nonfinite benchmark observation: ' + label)
        checks[label] = dict(observed=observed, minimum_exclusive=0., ok=observed > 0.)

    for name, volume in ref['volumes_m3'].items():
        check(name+':volume_m3', report['regions'][name]['volume_m3'], volume, relative=1.e-6)
        check(name+':power_w', report['source_power_w'][name], ref['source_w'][name], absolute=1.e-9, relative=1.e-6)
    if ref.get('closed_loop_basis') == 'lid_driven_velocity_and_zero_outer_flux':
        sections = report.get('closed_sections')
        if not sections or not sections.get('ok'):
            checks['closed_sections'] = dict(observed=False, ok=False)
        else:
            by_name = {row['name']: row for row in sections['sections']}
            for name, target in ref['section_rows'].items():
                row = by_name.get(name, {})
                ratio = min(row.get('forward_reverse_ratio', 0.), row.get('reverse_forward_ratio', 0.))
                checks[name + ':directional_flow_ratio'] = dict(observed=ratio, minimum=target['throughflow_ratio'],
                                                               ok=ratio >= target['throughflow_ratio'])
                check(name + ':symmetry_band', row.get('error', 1.0), 0., absolute=target['balance_band'])
                checks[name + ':section_conservation'] = dict(observed=row.get('error'), maximum=ref['max_section_error'],
                                                             ok=row.get('ok') is True and row.get('error', 1) <= ref['max_section_error'])
            check('outer_boundary_net_kg_s', sections['outer_boundary_net_kg_s'], 0.0,
                  absolute=spec['tolerances']['closed_section_abs_tol_kg_s'])
        for key, target in ref['metric_values'].items():
            check('metric:' + key, report['observables'][key], target, relative=ref['rel_tol'])
        return checks
    duties = {}
    for role, area in ref['areas_m2'].items():
        check(role+':area_m2', report['interface_temperature_k'][role]['area_a_m2'], area, relative=1.e-6)
        duty = -report['interfaces'][role]['into_a_w']
        duties[role] = duty
        target = _metric(spec, 'interface', role, 'heat_rate_w', 'integral')
        check(role+':monitor_w', report['observables'][target], duty, absolute=1.e-9, relative=1.e-6)
        if role in ref['duty_w']:
            check(role+':duty_w', duty, ref['duty_w'][role], absolute=ref['abs_tol_w'], relative=ref['rel_tol'])
        else:
            positive(role+':forward_w', duty)
    order = ref['ordered_duty']
    for left, right in zip(order, order[1:]):
        positive(left+'>'+right+':duty_w', duties[left]-duties[right])
    streams = ref['streams']
    if 'stream_basis' in ref and (inlet_heat is None or inlet_heat.keys() != streams.keys()):
        raise ValueError('Missing inlet conduction evidence')
    port_heat = {}
    for name, flow in streams.items():
        feed, exit_role = _ports(spec, name)
        inlet, outlet = (report['boundaries'][spec['bindings'][role]['zone']] for role in (feed, exit_role))
        check(name+':mass_kg_s', inlet['mass_flow_kg_s'], flow['mass_kg_s'], relative=.001)
        check(name+':exit_kg_s', -outlet['mass_flow_kg_s'], flow['mass_kg_s'], relative=.001)
        pressure = _metric(spec, 'boundary', feed, 'pressure_pa', 'area_average', exit_role)
        positive(name+':pressure_drop_pa', report['observables'][pressure])
        if name in ref.get('pressure_drop_pa', {}):
            check(name+':drag_pressure_pa', report['observables'][pressure], ref['pressure_drop_pa'][name],
                  relative=ref['rel_tol'])
        check(name+':inlet_k', inlet['temperature_k'], flow['inlet_k'], absolute=.001)
        t_out = report['observables'][_metric(spec, 'boundary', exit_role, 'temperature_k', 'mass_weighted_average')]
        check(name+':outlet_monitor_k', t_out, outlet['temperature_k'], absolute=1.e-6)
        # A fixed-temperature inlet can also conduct heat. The pressure outlet has zero normal gradient.
        conduction = inlet_heat[name] if inlet_heat is not None else 0.
        port_heat[name] = (t_out-flow['inlet_k']) * flow['capacity_w_k'] - conduction
        if len(streams) == 1:
            target = flow['inlet_k'] + (math.fsum(ref['source_w'].values()) + conduction) / flow['capacity_w_k']
            check(name+':outlet_k', t_out, target, absolute=ref['outlet_tol_k'])
    if len(streams) == 2:
        hot, cold = sorted(streams, key=lambda k: streams[k]['inlet_k'], reverse=True)
        positive(hot+':cooling_w', -port_heat[hot])
        positive(cold+':heating_w', port_heat[cold])
        check('stream_balance_w', port_heat[cold], -port_heat[hot], absolute=ref['abs_tol_w'], relative=ref['rel_tol'])
        for role, duty in duties.items():
            check(role+':stream_heat_w', duty, port_heat[cold], absolute=ref['abs_tol_w'], relative=ref['rel_tol'])
        maximum = min(s['capacity_w_k'] for s in streams.values()) * (streams[hot]['inlet_k']-streams[cold]['inlet_k'])
        positive('exchanger:remaining_capacity_w', maximum - port_heat[cold])
    return checks


def benchmark_inputs(run):
    store = RunStore(run)
    integrity = store.verify_spec_snapshot_integrity()
    verify_live_project(store, integrity)
    project = run.parent.parent
    spec = integrity['spec']
    if spec.get('execution') != 'regional_solve':
        raise ValueError('Require a regional_solve Run')
    ref_path = project/'inputs/reference/expected.json'
    manifest = json.loads((project/'inputs/input_manifest.json').read_bytes())
    if sum(e['rel_path'] == ref_path.relative_to(project).as_posix() for e in manifest['entries']) != 1:
        raise ValueError('Require one registered benchmark reference')
    reference = json.loads(ref_path.read_bytes(), object_pairs_hook=_unique_fields)
    validate_reference(spec, reference)
    return store, spec, reference


def assess(run):
    return assess_inputs(*benchmark_inputs(run))


def assess_inputs(store, spec, reference):
    run = store.run_dir
    evidence = evidence_check(store, spec)
    if evidence['verdict'] != MECHANICAL_MAX_VERDICT.value:
        return dict(run_dir=str(run), verdict=evidence['verdict'], reason=evidence.get('reason', 'Incomplete solve evidence'))
    report = evidence['balance']
    extra = {}
    heat = None
    if reference['streams'] and reference.get('cartesian_geometry'):
        try:
            heat = _inlet_conduction(run, spec, reference)
        except (ValueError, KeyError, OSError, IndexError) as exc:
            if 'stream_basis' in reference:
                return dict(run_dir=str(run), verdict=Verdict.UNKNOWN.value, reason=str(exc), source=report['source'])
            extra['inlet_diagnostic_error'] = str(exc)
        if heat is not None:
            extra['inlet_conduction_w'] = heat
            if 'stream_basis' not in reference:
                # Preserve the original pure-advection decision for previously frozen references.
                extra['diagnostic_only'] = compare(spec, reference, report, inlet_heat=heat)
    checks = compare(spec, reference, report, inlet_heat=heat if 'stream_basis' in reference else None)
    passed = checks and all(c['ok'] for c in checks.values())
    return dict(run_dir=str(run), verdict=MECHANICAL_MAX_VERDICT.value if passed else Verdict.FAIL.value,
                source=report['source'], checks=checks, interfaces=report['interfaces'], global_net_w=report['global_net_w'],
                **extra)

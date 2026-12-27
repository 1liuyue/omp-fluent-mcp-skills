"""Reconstruct and score an independent three-grid planar pressure-drop study."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import h5py
import numpy as np
from pydantic import Field, PositiveFloat

from ..meshing.channel import Contour, FlowRequest, identify_channel
from ..physics.scales import compute_gci, evaluate_gci_iteration_pairs
from ..project.manager import verify_live_project
from ..spec_identity import canonical_digest, physical_intent
from ..store import RunStore
from ..tx import compute_preview_sha256
from ..tx.case_spec_ir import is_finite_number
from ..tx.spec_compiler import _unique_fields
from ..tx.spec_fields import _Strict
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .cff_reader import read_cff_face_field_merged
from .connectivity import face_topology
from .solve_evidence import evidence_check, verified_solution


class ChannelReference(_Strict):
    pressure_drop_pa: PositiveFloat
    mass_flow_kg_s: PositiveFloat
    width_m: PositiveFloat
    length_m: PositiveFloat
    inlet_center_m: list[float] = Field(min_length=2, max_length=2)
    outlet_center_m: list[float] = Field(min_length=2, max_length=2)
    reference_relative_change: float = Field(ge=0)
    method: str = Field(min_length=1)


def _pinned_json(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('channel_input_changed')
    return json.loads(data, object_pairs_hook=_unique_fields)


def _delta(samples):
    up, down = samples['p_up'], samples['p_down']
    if not is_finite_number(up) or not is_finite_number(down) or not math.isfinite(up-down):
        raise ValueError('invalid_pressure_sample')
    return up-down


def _check_lines(points, faces, zones, owners, others, channel, ny):
    """Verify transverse coverage from the reloaded mesh, independent of face order or normal."""
    stations = [0., *channel['taps_m'], channel['length_m']]
    spans = {}
    eps = channel['length_m']*1.e-8
    for zone, station in zip(('feed','upstream','downstream','discharge'), stations, strict=True):
        span, has_neighbor = zones[zone]
        interior = zone in ('upstream','downstream')
        if (span.stop-span.start != ny or has_neighbor != interior or np.any(owners[span] < 0)
                or np.any((others[span] >= 0) != interior)):
            raise ValueError('wrong_transverse_face_ownership')
        lines = points[np.asarray(faces[span])]
        if (lines.shape != (ny, 2, 2) or not np.isfinite(lines).all()
                or np.max(abs(lines[:, :, 0] - station)) > eps):
            raise ValueError('wrong_transverse_location')
        limits = np.sort(lines[:, :, 1], axis=1)
        limits = limits[np.argsort(limits[:, 0])]
        lo, hi = [float(np.interp(station, channel['knots_m'], channel[side])) for side in ('lower_m','upper_m')]
        if (abs(limits[0, 0]-lo) > eps or abs(limits[-1, 1]-hi) > eps
                or np.any(limits[:, 1] <= limits[:, 0]) or np.any(abs(limits[1:, 0]-limits[:-1, 1]) > eps)):
            raise ValueError('incomplete_transverse_section')
        spans[zone] = dict(x_m=station, width_m=hi-lo, faces=ny)
    return spans


def _pressure_readback(points, faces, zones, pressure):
    """Integrate static pressure over the actual cut lengths at unit depth."""
    if pressure.shape != (len(faces),):
        raise ValueError('unexpected_channel_face_field')
    result = {}
    for target, name in (('p_up', 'upstream'), ('p_down', 'downstream')):
        span, _ = zones[name]
        segments = points[np.asarray(faces[span])]
        lengths = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
        values = pressure[span]
        if (not len(values) or not np.isfinite(values).all()
                or not np.isfinite(lengths).all() or np.any(lengths <= 0)):
            raise ValueError('invalid_pressure_section')
        result[target] = float(np.average(values, weights=lengths))
    return result


def observe_channel(run, pins):
    run = Path(run).resolve(strict=True)
    if not (run/'.evidence/state.db').is_file():
        raise ValueError('missing_channel_run')
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    spec = anchor['spec']
    job = store.get_kv('solve_job')
    if not job or job.get('state') != 'completed' or store.has_unresolved_transactions():
        raise ValueError('completed_channel_worker_required')
    method = store.solve_approval_method(job)
    if method not in ('oob-cli','oob-tty','oob-hmac-token'):
        raise ValueError('missing_solve_provenance')
    receipt, src = verified_solution(store, verify_fields=True)
    if store.get_run_meta(flush_projections=False)['run_id'] != run.name:
        raise ValueError('channel_run_binding_mismatch')
    tx = next(t for t in store.list_transactions() if t['tx_id'] == src['tx_id'])
    request = json.loads(tx['request_json'], object_pairs_hook=_unique_fields)
    cap = request['context']['capabilities']
    binding = dict(request, layer='solve', run_id=run.name, spec_sha256=anchor['spec_sha256'],
                   snapshot_sha256=anchor['snapshot_file_sha256'], backend='pyfluent-'+cap['product_version'])
    if (cap['mode'] != 'solver' or cap['dimension'] != 2 or request['patch'] != dict(solve_spec=True)
            or tx['idempotency_key'] != job['job_id'] or tx['tx_id'] != job['detail']
            or tx['preview_sha256'] != job['preview_sha256']
            or compute_preview_sha256(binding) != tx['preview_sha256']):
        raise ValueError('channel_job_binding_mismatch')
    root = run.parent.parent/'inputs'
    entries = _pinned_json(root/'input_manifest.json', anchor['input_manifest_sha256'])['entries']
    manifest = {e['rel_path']: e['sha256'] for e in entries}
    if (len(manifest) != len(entries)
            or manifest.get(spec['source']['rel_path']) != spec['source']['sha256']
            or manifest.get('inputs/reference/contour.json') != pins['contour']
            or manifest.get('inputs/prompts/request.json') != pins['request']):
        raise ValueError('channel_input_changed')
    cfg = FlowRequest.model_validate(_pinned_json(root/'prompts/request.json', pins['request']))
    contour = Contour.model_validate(_pinned_json(root/'reference/contour.json', pins['contour']))
    channel = identify_channel(contour, cfg)
    record = _pinned_json(root/'reference/discretization.json', manifest['inputs/reference/discretization.json'])
    grid = record['grid']
    if (spec['schema_version'] != 2 or spec['source']['dimension'] != 2
            or spec['physics']['two_dim_space'] != 'planar' or spec['physics']['energy'] is not False
            or channel != record['channel'] or grid['cell_count'] != spec['source']['cell_count']
            or grid['nx'] * grid['ny'] != grid['cell_count'] or record['mesh_sha256'] != spec['source']['sha256']
            or spec['source']['kind'] != 'mesh' or spec['source']['planar_depth_m'] != 1.
            or spec['physics']['turbulence'] != 'laminar' or spec['physics']['time_mode'] != 'steady'
            or spec['fluid']['density_kg_m3'] != cfg.density_kg_m3
            or spec['fluid']['viscosity_pa_s'] != cfg.viscosity_pa_s
            or spec['boundaries']['inlet']['velocity_m_s'] != cfg.velocity_m_s
            or spec['boundaries']['outlet']['gauge_pressure_pa'] != 0.
            or spec['bindings']['inlet']['zone'] != 'feed' or spec['bindings']['outlet']['zone'] != 'discharge'
            or spec['boundaries']['wall']['kind'] != 'wall' or spec['bindings']['wall']['zone'] != 'walls'):
        raise ValueError('inconsistent_channel_specification')
    for name, zone in [('p_up', 'upstream'), ('p_down', 'downstream')]:
        m = spec['measurements'][name]
        if (m['kind'], m['field'], m['reduction'], m.get('interior_zone'), m['zones']) != (
                'surface', 'pressure_pa', 'area_average', zone, [zone]):
            raise ValueError('unexpected_pressure_target')
    evidence = evidence_check(store, spec)
    if evidence['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('channel_evidence_incomplete:'+str(evidence.get('reason')))
    if evidence['balance']['source']['tx_id'] != tx['tx_id']:
        raise ValueError('channel_solution_changed')
    final = run/'solve/final'
    with h5py.File(final/'final.cas.h5', 'r') as handle:
        mesh = handle['meshes/1']
        if int(np.asarray(mesh.attrs['cellCount']).item()) != grid['cell_count']:
            raise ValueError('channel_cell_count_mismatch')
        topology = face_topology(mesh)
        cuts = _check_lines(*topology, channel, grid['ny'])
    pressure = read_cff_face_field_merged(final/'final.dat.h5', 'SV_P')['values']
    independent = _pressure_readback(*topology[:3], pressure)
    stage, = receipt['stages']
    batches = stage['batches']
    samples = [_delta(row['measurements']) for row in batches]
    drop = _delta(receipt['methods']['measurements'])
    tail = samples[-3:] + [drop]
    for name, value in independent.items():
        target = spec['measurements'][name]
        reported = receipt['methods']['measurements'][name]
        limit = target['absolute_tol'] + abs(reported)*target['relative_tol']
        if abs(value-reported) > limit:
            raise ValueError('channel_pressure_readback_mismatch')
    feed = evidence['ports']['feed']['net_kg_s']
    out = -evidence['ports']['discharge']['net_kg_s']
    if (len(samples) < 3 or not all(is_finite_number(v) and v > 0 for v in (drop, feed, out))
            or not math.isclose(feed, out, rel_tol=spec['tolerances']['mass_balance_rel_tol'])):
        raise ValueError('channel_sign_or_balance')
    return dict(run_id=run.name, job_id=job['job_id'], transaction_id=tx['tx_id'], approval_method=method,
                snapshot_sha256=anchor['snapshot_file_sha256'], mesh_sha256=spec['source']['sha256'],
                cas_sha256=receipt['cas_sha256'], dat_sha256=receipt['dat_sha256'], receipt_sha256=src['receipt_sha256'],
                intent_sha256=canonical_digest(physical_intent(spec)), channel=channel, grid=grid, sections=cuts,
                coupling=spec['solution']['coupling'], last=stage['last'], batch_count=len(samples),
                stop=stage['stop'], pressure_history_pa=samples, iteration_range_pa=max(tail)-min(tail),
                pressure_drop_pa=drop, pressures_pa=receipt['methods']['measurements'],
                cff_pressures_pa=independent, cff_pressure_drop_pa=_delta(independent),
                inlet_mass_flow_kg_s=feed, outlet_mass_flow_kg_s=out, mass_error=abs(feed-out)/feed,
                stages=evidence['stages'], verdict=evidence['verdict'])


def convergence_grid(rows, *, limit_pct=3., max_change_pct=1.):
    """Require matching intent, geometry and graded-grid family before estimating order."""
    if (len(rows) != 3 or not all(is_finite_number(x) and x > 0 for x in (limit_pct, max_change_pct))
            or any(r['verdict'] != MECHANICAL_MAX_VERDICT.value for r in rows)
            or any(len({r[key] for r in rows}) != 3 for key in ('run_id','mesh_sha256','cas_sha256'))
            or any(r['intent_sha256'] != rows[0]['intent_sha256'] or r['channel'] != rows[0]['channel']
                   or r['grid']['stretch'] != rows[0]['grid']['stretch'] for r in rows)):
        raise ValueError('incompatible_channel_study')
    for row in rows:
        grid = row['grid']
        if (any(type(grid[k]) is not int or grid[k] <= 0 for k in ('nx', 'ny', 'cell_count'))
                or grid['nx']*grid['ny'] != grid['cell_count']
                or not is_finite_number(grid['stretch']) or not 0 < grid['stretch'] <= 2):
            raise ValueError('invalid_grid_dimensions')
    rows = sorted(rows, key=lambda r: r['grid']['cell_count'])
    values = [r['pressure_drop_pa'] for r in rows]
    spans = [r['iteration_range_pa'] for r in rows]
    if (any(not is_finite_number(v) or v <= 0 for v in values)
            or any(not is_finite_number(s) or s < 0 for s in spans)):
        raise ValueError('invalid_grid_observation')
    ratios = []
    for a, b in zip(rows, rows[1:]):
        ga, gb = a['grid'], b['grid']
        ratio = gb['ny']/ga['ny']
        if (ratio < 1.3 or not math.isclose(ratio, gb['nx']/ga['nx'])
                or not math.isclose(ratio**2, gb['cell_count']/ga['cell_count'])):
            raise ValueError('invalid_grid_refinement_ratio')
        ratios.append(ratio)
    scatter = evaluate_gci_iteration_pairs(values, spans, .25)
    change = abs(values[-2]/values[-1]-1.)*100
    result = dict(pressure_drop_pa=values, ratios=ratios, iteration_pairs=scatter,
                  fine_change_pct=change, limit_pct=limit_pct, max_change_pct=max_change_pct,
                  verdict=Verdict.UNKNOWN.value, mode='sensitivity_only')
    if not all(p['resolved'] for p in scatter):
        return dict(result, reason='iteration_scatter_dominates')
    grid = compute_gci(*values, ratios[1], ratios[0])
    result.update(grid)
    if grid['mode'] == 'gci_valid' and (change > max_change_pct or
            max(grid['gci_medium_pct'], grid['gci_fine_pct']) > limit_pct):
        result.update(verdict=Verdict.FAIL.value, reason='grid_tolerance_exceeded')
    return result


def score_channel(rows, answer, *, sha256, pressure_tolerance=.02):
    """Only open the custodian's answer after verified observations have been collected."""
    grid = convergence_grid(rows)
    if not is_finite_number(pressure_tolerance) or pressure_tolerance <= 0:
        raise ValueError('invalid_reference_tolerance')
    data = Path(answer).read_bytes()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise ValueError('channel_answer_changed')
    ref = ChannelReference.model_validate(json.loads(data, object_pairs_hook=_unique_fields))
    fine = max(rows, key=lambda r: r['grid']['cell_count'])
    channel = fine['channel']
    geometry = (all(math.isclose(channel[k], getattr(ref, k), rel_tol=1.e-7) for k in ('length_m','width_m'))
                and all(math.dist(channel[k], getattr(ref, k)) <= ref.width_m*1.e-6
                        for k in ('inlet_center_m','outlet_center_m')))
    if any(not is_finite_number(r[k]) for r in rows for k in ('inlet_mass_flow_kg_s','outlet_mass_flow_kg_s')):
        raise ValueError('invalid_mass_sample')
    mass = max(abs(r[k]/ref.mass_flow_kg_s-1.) for r in rows for k in ('inlet_mass_flow_kg_s','outlet_mass_flow_kg_s'))
    error = abs(fine['pressure_drop_pa']/ref.pressure_drop_pa-1.)
    ok = geometry and mass <= 1.e-4 and error <= pressure_tolerance and ref.reference_relative_change <= .005
    return dict(reference=ref.model_dump(), geometry_matches=geometry, max_mass_relative_error=mass,
                pressure_relative_error=error, pressure_tolerance=pressure_tolerance,
                physical_reference_ok=ok, grid=grid, verdict=grid['verdict'] if ok else Verdict.FAIL.value)

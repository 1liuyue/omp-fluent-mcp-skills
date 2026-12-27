"""Inspect final CFF geometry, signed multiport balances and y+ for generated 3D SST runs."""
from __future__ import annotations

import json
import math
from pathlib import Path

import h5py
import numpy as np

from ..meshing.feedback import wall_feedback
from ..project.manager import verify_live_project
from ..store import RunStore, sha256_file
from ..tx import compute_preview_sha256
from ..tx.case_spec_ir import is_finite_number
from ..tx.spec_compiler import _unique_fields
from ..verdicts import MECHANICAL_MAX_VERDICT
from .connectivity import face_topology, zone_face_areas
from .friction import friction_fit
from .solve_evidence import evidence_check, verified_solution


def _load(run):
    run = Path(run).resolve(strict=True)
    if not (run/'.evidence/state.db').is_file():
        raise ValueError('missing_internal_flow_run')
    store = RunStore(run)
    anchor = store.verify_spec_snapshot_integrity()
    verify_live_project(store, anchor)
    job = store.get_kv('solve_job')
    if not job or job.get('state') != 'completed' or store.has_unresolved_transactions():
        raise ValueError('completed_internal_flow_worker_required')
    method = store.solve_approval_method(job)
    if method not in ('oob-cli','oob-tty','oob-hmac-token'):
        raise ValueError('missing_solve_provenance')
    receipt, src = verified_solution(store, verify_fields=True)
    tx = next(t for t in store.list_transactions() if t['tx_id'] == src['tx_id'])
    request = json.loads(tx['request_json'], object_pairs_hook=_unique_fields)
    cap = request['context']['capabilities']
    binding = dict(request, layer='solve', run_id=run.name, spec_sha256=anchor['spec_sha256'],
                   snapshot_sha256=anchor['snapshot_file_sha256'], backend='pyfluent-'+cap['product_version'])
    if (cap['mode'] != 'solver' or cap['dimension'] != 3 or request['patch'] != dict(solve_spec=True)
            or tx['idempotency_key'] != job['job_id'] or tx['tx_id'] != job['detail']
            or tx['preview_sha256'] != job['preview_sha256']
            or compute_preview_sha256(binding) != tx['preview_sha256']):
        raise ValueError('internal_flow_job_binding_mismatch')
    return run, store, anchor, receipt, src, job, method


def _inspect(mesh, grid):
    points, faces, zones, owners, others = face_topology(mesh)
    if points.shape[1] != 3 or int(np.asarray(mesh.attrs['cellCount']).item()) != grid['cell_count']:
        raise ValueError('unexpected_mesh_dimension_or_size')
    pipe = 'taps_m' in grid
    bend = 'bend' in grid
    if sum((pipe, bend, 'geometry' in grid)) != 1:
        raise ValueError('ambiguous_flow_mesh')
    if bend:
        counts = {4: grid['hexahedra']}
    elif pipe:
        counts = {4: grid['hexahedra'], 6: grid['core_prisms']}
    else:
        counts = {2: grid['tets'], 6: grid['prisms'], 5: grid['pyramids']}
    types = np.concatenate([x['cell-types'][:].ravel() for x in mesh['cells/ctype'].values()])
    if dict(zip(*np.unique(types, return_counts=True), strict=True)) != {k:v for k,v in counts.items() if v}:
        raise ValueError('unexpected_final_cell_types')
    if pipe:
        positions = dict(feed=0., discharge=grid['length_m'], **grid['taps_m'])
        cuts = {k: dict(centroid_m=[x,0,0], outward_normal=[-1 if k=='feed' else 1,0,0],
                        area_m2=grid['area_m2']) for k,x in positions.items()}
    else:
        cuts = grid['ports'] if bend else grid['geometry']['ports']
    areas = zone_face_areas(mesh, list(cuts))
    result = {}
    for name, cap in cuts.items():
        span, adjacent = zones[name]
        if bend and span.stop-span.start != grid['faces'][name]:
            raise ValueError('wrong_bend_port_face_count')
        inside = name in grid.get('taps_m', {})
        if inside != adjacent or (owners[span] < 0).any() or ((others[span] >= 0) != inside).any():
            raise ValueError('section_face_ownership')
        normal = np.array(cap['outward_normal'])
        area = float(areas[name].sum())
        center = np.array(cap['centroid_m'])
        total = np.zeros(3)
        for ids in faces[span]:
            pts = points[ids]
            delta = pts-center
            if np.max(abs(delta @ normal)) > 1e-7:
                raise ValueError('wrong_pressure_section_or_port_plane')
            tri = np.cross(delta, np.roll(delta, -1, axis=0))
            weights = (tri @ normal)/2
            if not inside and weights.sum() >= 0:
                raise ValueError('wrong_port_normal')
            total += np.sign(weights.sum())*(weights @ (delta+np.roll(delta,-1,axis=0)))/3
        offset = float(np.linalg.norm(total)/area)
        if (abs(area/cap['area_m2']-1) > (1.e-6 if pipe or bend else .05)
                or offset > math.sqrt(area)*.01):
            raise ValueError('wrong_pressure_section_or_port_area')
        result[name] = dict(area_m2=area, faces=span.stop-span.start, centroid_error_m=offset,
                            area_relative_error=abs(area/cap['area_m2']-1))
    wall, neighbour = zones['walls']
    if bend and wall.stop-wall.start != grid['faces']['walls']:
        raise ValueError('wrong_bend_wall_face_count')
    if neighbour or np.any(owners[wall] < 0) or (not pipe and not np.all(types[owners[wall]] == (4 if bend else 6))):
        raise ValueError('missing_prism_wall_coverage')
    return result


def observe_internal_flow(run, *, target_p95=1., remaining_attempts=0, max_cells=None):
    run, store, anchor, receipt, source, job, method = _load(run)
    spec = anchor['spec']
    root = run.parent.parent
    inputs = root/'inputs'
    manifest = json.loads((inputs/'input_manifest.json').read_bytes(), object_pairs_hook=_unique_fields)
    plan = inputs/'reference/discretization.json'
    hashes = {row['rel_path']:row['sha256'] for row in manifest['entries']}
    if hashes.get('inputs/reference/discretization.json') != sha256_file(plan):
        raise ValueError('unregistered_flow_recipe')
    record = json.loads(plan.read_bytes(), object_pairs_hook=_unique_fields)
    grid = record['grid']
    if 'geometry' in grid and grid['geometry']['step_sha256'] not in {
            digest for key,digest in hashes.items() if key.startswith('inputs/geometry/')}:
        raise ValueError('unregistered_step_input')
    if (record['mesh_sha256'] != spec['source']['sha256'] or spec['physics']['turbulence'] != 'sst-k-omega'
            or spec['regime']['compressible'] or spec['physics']['time_mode'] != 'steady'):
        raise ValueError('wrong_flow_regime_or_mesh')
    evidence = evidence_check(store, spec)
    if evidence['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('incomplete_solve_evidence')
    stage, = receipt['stages']
    if stage['stop'] != 'converged' or not all(receipt[k] for k in ('finite_ok','reloaded','final_verified')):
        raise ValueError('unqualified_flow_trial')
    with h5py.File(run/'solve/final/final.cas.h5', 'r') as handle:
        sections = _inspect(handle['meshes/1'], grid)
    flux = evidence['ports']
    feeds = {k for k,v in spec['boundaries'].items() if v['kind']=='velocity-inlet'}
    exits = {k for k,v in spec['boundaries'].items() if v['kind']=='pressure-outlet'}
    net = {k:v['net_kg_s'] for k,v in flux.items()}
    if (not feeds or not exits or set(net) != feeds|exits or set(net) != sections.keys()-grid.get('taps_m', {}).keys()
            or not all(is_finite_number(v) and (v if k in feeds else -v) > 0 for k,v in net.items())):
        raise ValueError('invalid_port_coverage_or_direction')
    incoming = sum(net[k] for k in feeds)
    imbalance = abs(math.fsum(net.values()))/incoming
    if imbalance > spec['tolerances']['mass_balance_rel_tol']:
        raise ValueError('mass_imbalance')
    last = stage['batches'][-1]
    drops = {f'drop:{a}:{z}':last['observables'][f'drop:{a}:{z}'] for a in sorted(feeds) for z in sorted(exits)}
    if not all(map(is_finite_number, drops.values())):
        raise ValueError('invalid_mass_weighted_static_pressure_drop')
    fluid = spec['fluid']
    fit = None
    if 'taps_m' in grid:
        for name in grid['taps_m']:
            m = spec['measurements'][name]
            if (m['field'],m['reduction'],m['interior_zone'],receipt['methods']['measurement_units'][name]) != (
                    'pressure_pa','area_average',name,'Pa'):
                raise ValueError('wrong_pressure_measurement')
        fit = friction_fit(grid['taps_m'], receipt['methods']['measurements'], diameter_m=grid['diameter_m'],
                           area_m2=sections['feed']['area_m2'], density_kg_m3=fluid['density_kg_m3'],
                           viscosity_pa_s=fluid['viscosity_pa_s'], mass_flow_kg_s=incoming)
    feedback = wall_feedback(store, target=target_p95, heights={'wall':grid['first_height_m']},
                             remaining_attempts=remaining_attempts, max_cells=max_cells)
    wall = feedback['walls']['wall']
    stats = wall['audit']['summary']
    resolved = (feedback['status']=='advisory' and wall['meets_low_re']
                and stats['median'] <= 1 and stats['p95'] <= target_p95)
    detail = {}
    if 'bend' in grid:
        detail = dict(cells=grid['cell_count'], iterations=stage['completed'],
                      blockers=['flow_warnings'] if stage['pathology'] else [])
    return dict(**detail, run_id=run.name, job_id=job['job_id'], transaction_id=source['tx_id'], approval_method=method,
                snapshot_sha256=anchor['snapshot_file_sha256'], mesh_sha256=spec['source']['sha256'],
                cas_sha256=receipt['cas_sha256'], dat_sha256=receipt['dat_sha256'], receipt_sha256=source['receipt_sha256'],
                sections=sections, grid=grid, coupling=receipt['methods']['coupling'],
                schemes=receipt['methods']['discretization'], last=stage['last'], batch_count=len(stage['batches']),
                stop=stage['stop'], ports=flux, mass_error=imbalance, drops_pa=drops, fit=fit,
                measurements=receipt['methods']['measurements'] if spec.get('measurements') else {},
                wall_resolved=resolved, feedback=feedback)

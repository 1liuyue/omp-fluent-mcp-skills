"""Derive a remesh from a verified parent, never from caller-supplied scalar values."""
import json
import math
import h5py
import numpy as np

from .binding import verified_mesh_receipt
from .feedback import wall_feedback, predict_mesh_resources
from ..post.cff_pair import _scalar, read_cell_field
from ..post.connectivity import face_topology
from ..post.solve_evidence import evidence_check, verified_solution
from ..store import RunStore
from ..verdicts import MECHANICAL_MAX_VERDICT


def _cells(mesh):
    points,faces,_,a,b=face_topology(mesh)
    if points.shape[1]!=3:
        raise ValueError('expected_3D_mesh')
    sizes=np.fromiter(map(len,faces),dtype=int)
    centers=np.add.reduceat(points[np.concatenate(faces)],np.cumsum(sizes)-sizes)/sizes[:,None]
    inner=b>=0
    cell=np.zeros((_scalar(mesh.attrs['cellCount']),3))
    np.add.at(cell,a,centers)
    np.add.at(cell,b[inner],centers[inner])
    cell /= (np.bincount(a,minlength=len(cell))+np.bincount(b[inner],minlength=len(cell)))[:,None]
    return cell,a[inner],b[inner]


def hot_regions(store, field, *, size_m, radius_m, limit=8, axis=None):
    """Bounded spherical controls centered at high neighbor jumps or reverse-flow cells."""
    if not (0<size_m<radius_m<math.inf and type(limit)==int and 1<=limit<=32):
        raise ValueError('invalid sizing bounds')
    receipt,_ = verified_solution(store,verify_fields=True)
    if any(s['stop']!='converged' for s in receipt['stages']):
        raise ValueError('trial_not_converged')
    root = store.run_dir/'solve/final'
    with h5py.File(root/'final.cas.h5') as cas,h5py.File(root/'final.dat.h5') as dat:
        xyz,a,b = _cells(cas['meshes/1'])
        group = dat['results/1/phase-1/cells']
        if field in ('speed','reverse'):
            u=np.column_stack([read_cell_field(group['SV_'+k]) for k in 'UVW'])
            if field=='reverse':
                if axis is None or len(axis)!=3 or not math.isclose(np.linalg.norm(axis),1.):
                    raise ValueError('reverse flow requires an explicit unit direction')
                score=-(u@axis)
            else:
                values=np.linalg.norm(u,axis=1)
        elif field=='temperature':
            values=read_cell_field(group['SV_T'])
        else:
            values=read_cell_field(group['SV_Y'],receipt['pair']['species'].index(field))
    if field!='reverse':
        slopes=np.abs(values[a]-values[b])/np.linalg.norm(xyz[a]-xyz[b],axis=1)
        score=np.zeros(len(xyz))
        np.maximum.at(score,a,slopes)
        np.maximum.at(score,b,slopes)
    if not np.isfinite(score).all():
        raise ValueError('invalid_field_gradient')
    centers=[]
    for index in np.argsort(-score,kind='stable'):
        if len(centers)>=limit or score[index]<=0:
            break
        if all(math.dist(xyz[index],point)>=radius_m for point in centers):
            centers.append(xyz[index].tolist())
    return [dict(center_m=point,size_m=size_m,radius_m=radius_m) for point in centers]


def _verified_trial(store, spec):
    check = evidence_check(store, spec)
    if check['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('unqualified_mesh_trial:' + check.get('reason', check['verdict']))
    return check['balance']


def feedback_plan(parent, field=None, *, method=None, axis=None):
    integrity=parent.verify_spec_snapshot_integrity()
    if not integrity['ok'] or not (integrity.get('spec') or {}).get('mesh'):
        raise ValueError('invalid_parent_snapshot')
    spec=integrity['spec']
    cfg=spec['mesh']
    if spec['source']['kind'] != 'step' or spec.get('study_point'):
        raise ValueError('standalone_step_trial_required')
    balance = _verified_trial(parent, spec)
    advice = wall_feedback(parent)
    if advice['status'] != 'advisory':
        raise ValueError(advice['reason'])
    if advice['source'] != balance['source']:
        raise ValueError('changed_solution')
    if not field and advice['decision'] == 'hold':
        raise ValueError('no_refinement_needed')
    if not cfg['remaining_attempts']:
        raise ValueError('no_remaining_remesh_budget')
    if advice['cell_count'] >= cfg['max_cells']:
        raise ValueError('cell_limit_reached')
    factor = advice['height_factor']
    refined = dict(cfg, first_height_m=advice['proposed_height_m'], remaining_attempts=cfg['remaining_attempts']-1)
    if method is not None:
        refined['method']=method
    if field:
        if refined['method']!='gmsh-hxt-bl-poly':
            raise ValueError('local_ball_sizing_requires_explicit_gmsh_method')
        refined['refinements']=hot_regions(parent,field,size_m=cfg['min_size_m'],radius_m=2*cfg['max_size_m'],axis=axis)
    if field and factor == 1 and refined['refinements'] == cfg['refinements']:
        raise ValueError('no_refinement_needed')
    return dict(mesh=refined,case_sha256=advice['case_sha256'],data_sha256=advice['data_sha256'],
                parent_snapshot=integrity['snapshot_file_sha256'],parent_run_id=parent.run_dir.name,
                height_factor=factor,gradient_field=field,flow_axis=axis,
                parent_receipt_sha256=advice['source']['receipt_sha256'],
                wall_p95={role: w['audit']['summary']['p95'] for role, w in advice['walls'].items()})


def _comparison_basis(spec):
    src = spec['source']
    if src['dimension'] != 3:
        raise ValueError('comparison_requires_3D')
    mesh = spec.get('mesh', {})
    geometry = (src['kind'], src['sha256'], src['coord_unit'], mesh.get('selectors'), mesh.get('remaining_wall'),
                {role: binding['zone'] for role, binding in spec['bindings'].items()})
    physics = {k: spec[k] for k in ('physics', 'boundaries', 'fluid', 'regions', 'operating_point', 'tolerances', 'solution')}
    return geometry, physics


def compare_trials(first, second):
    if first.run_dir == second.run_dir:
        raise ValueError('distinct_mesh_trials_required')
    results = []
    for store in (first, second):
        anchor = store.verify_spec_snapshot_integrity()
        if not anchor['ok'] or not anchor.get('spec'):
            raise ValueError('invalid_trial_snapshot')
        spec = anchor['spec']
        geometry, physics = _comparison_basis(spec)
        if results and geometry != baseline_geometry:
            raise ValueError('incompatible_trial_geometry')
        if results and physics != baseline_physics:
            raise ValueError('incompatible_trial_physics')
        baseline_geometry, baseline_physics = geometry, physics
        balance = _verified_trial(store, spec)
        source = balance['source']
        receipt, current = verified_solution(store, verify_fields=False)
        # fields_rehashed describes the check, not the identity of the solution.
        if any(current[key] != source[key] for key in ('tx_id', 'receipt_sha256')):
            raise ValueError('changed_solution')
        root=store.run_dir/'solve/final'
        with h5py.File(root/'final.cas.h5') as case,h5py.File(root/'final.dat.h5') as data:
            mesh=case['meshes/1']
            _, _, zones, owner, _ = face_topology(mesh)
            p=read_cell_field(data['results/1/phase-1/cells/SV_P'])
            if not np.isfinite(p).all():
                raise ValueError('nonfinite_trial_pressure')
            pressure = {r: float(np.mean(p[owner[zones[spec['bindings'][r]['zone']][0]]]))
                        for r, bc in spec['boundaries'].items() if bc['kind'].endswith(('inlet', 'outlet'))}
            drops={a+'->'+b:pa-pb for a,pa in pressure.items() for b,pb in pressure.items()
                   if spec['boundaries'][a]['kind'].endswith('inlet') and spec['boundaries'][b]['kind'].endswith('outlet')}
        wall = wall_feedback(store)
        if wall['source'] != source:
            raise ValueError('changed_solution')
        if wall['status'] == 'blocked' and wall.get('decision') != 'refine':
            raise ValueError(wall['reason'])
        results.append(dict(run=store.run_dir.name,source=source,cells=receipt['pair']['cell_count'],
            stops=[s['stop'] for s in receipt['stages']],metrics=balance['metrics'],
            observables=receipt['stages'][-1]['batches'][-1].get('observables', {}),
            wall_p95={r: w['audit']['summary']['p95'] for r,w in wall.get('walls', {}).items()},
            pressure_drop_pa=drops,wall_feedback=wall,fluxes=receipt['fluxes']))
    before, after = results
    delta = {'cells': after['cells'] - before['cells']}
    for field in ('pressure_drop_pa', 'observables', 'wall_p95'):
        if before[field].keys() != after[field].keys():
            raise ValueError('incompatible_trial_measurements')
        delta[field] = {k: after[field][k] - value for k, value in before[field].items()}
    return dict(status='compared',runs=results,second_minus_first=delta,pressure_basis='adjacent_cell_per_boundary_face_arithmetic_mean',
                mesh_independent=False,physical_qualified=False)


def resource_envelope(runs, cells, *, stage='solve'):
    if stage not in ('mesh', 'solve'):
        raise ValueError('expected mesh or solve stage')
    samples=[]
    for run in runs:
        store=RunStore(run)
        integrity = store.verify_spec_snapshot_integrity()
        if not integrity['ok'] or not (integrity.get('spec') or {}).get('mesh'):
            raise ValueError('verified_mesh_recipe_required')
        spec = integrity['spec']
        if stage == 'mesh':
            _, receipt = verified_mesh_receipt(store, spec)
            sample = {key: receipt[key] for key in ('cell_count', 'disk_bytes', 'elapsed_s', 'peak_sampled_rss_bytes')}
            sample['signature'] = dict(receipt['signature'], method=receipt['method'])
            samples.append(sample)
            continue
        receipt,src=verified_solution(store,verify_fields=True)
        rows=store.list_transactions()
        final=next(r for r in rows if r['tx_id']==src['tx_id'])
        stats=json.loads(final['readback_json'])
        session=json.loads(final['request_json'])['context']
        signature=dict(profile_sha256=session['capabilities']['profile_sha256'],topology=spec['mesh']['method'],
                       equations=spec['physics'],species=spec['fluid'].get('species',[]),precision='double',
                       cores=session['session']['cores'])
        samples.append(dict(signature=signature,cell_count=receipt['pair']['cell_count'],
            disk_bytes=sum(a['size_bytes'] for a in store.list_artifacts() if a['role'] in ('final_case','final_data')),
            elapsed_s=stats['elapsed_s'],peak_sampled_rss_bytes=stats['peak_sampled_rss_bytes']))
    signature = samples[0]['signature']
    result = predict_mesh_resources(samples, signature, cells)
    return dict(result, stage=stage, signature=signature, excluded_samples=len(samples)-result['sample_count'])


def compute_bl_first_height_update(
    *,
    current_first_height_m: float,
    measured_yplus_p95: float,
    target_yplus: float,
    min_ratio: float = 0.4,
    max_ratio: float = 2.5,
    tolerance_band: tuple[float, float] = (0.8, 1.2),
    max_first_height_m: float | None = None,
) -> dict:
    """Compute a bounded single-step boundary-layer first-cell height update from measured wall y+ p95.

    Uses linear wall-unit scaling y1_new = y1 * clamp(target_yplus / measured_yplus_p95, min_ratio, max_ratio).
    """
    import math

    for name, val in (
        ('current_first_height_m', current_first_height_m),
        ('measured_yplus_p95', measured_yplus_p95),
        ('target_yplus', target_yplus),
        ('min_ratio', min_ratio),
        ('max_ratio', max_ratio),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) <= 0:
            raise ValueError(f'{name} must be a positive finite number')
    if min_ratio > 1.0 or max_ratio < 1.0 or min_ratio > max_ratio:
        raise ValueError('Require 0 < min_ratio <= 1 <= max_ratio')
    low_band, high_band = tolerance_band
    if not (0 < low_band <= 1.0 <= high_band):
        raise ValueError('Invalid tolerance_band')

    y1 = float(current_first_height_m)
    yp = float(measured_yplus_p95)
    target = float(target_yplus)
    raw_ratio = target / yp
    if low_band * target <= yp <= high_band * target:
        return dict(
            action='keep',
            current_first_height_m=y1,
            new_first_height_m=y1,
            measured_yplus_p95=yp,
            target_yplus=target,
            raw_ratio=raw_ratio,
            applied_ratio=1.0,
            clamped=False,
        )

    clamped_ratio = min(float(max_ratio), max(float(min_ratio), raw_ratio))
    new_y1 = y1 * clamped_ratio
    clamped = clamped_ratio != raw_ratio
    if max_first_height_m is not None:
        if isinstance(max_first_height_m, bool) or not isinstance(max_first_height_m, (int, float)) or not math.isfinite(float(max_first_height_m)) or float(max_first_height_m) <= 0:
            raise ValueError('max_first_height_m must be positive and finite')
        if new_y1 > float(max_first_height_m):
            new_y1 = float(max_first_height_m)
            clamped_ratio = new_y1 / y1
            clamped = True

    return dict(
        action='refine' if new_y1 < y1 else 'coarsen',
        current_first_height_m=y1,
        new_first_height_m=new_y1,
        measured_yplus_p95=yp,
        target_yplus=target,
        raw_ratio=raw_ratio,
        applied_ratio=clamped_ratio,
        clamped=clamped,
    )

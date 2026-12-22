"""Derive a remesh from a verified parent, never from caller-supplied scalar values."""
import json
import math
import h5py
import numpy as np

from .feedback import wall_feedback, predict_mesh_resources
from ..post.cff_pair import _scalar, read_cell_field
from ..post.connectivity import face_topology
from ..post.solve_evidence import verified_solution, conservation_metrics
from ..store import RunStore


def _cells(mesh):
    points,faces,zones,a,b=face_topology(mesh)
    if points.shape[1]!=3:
        raise ValueError('expected_3D_mesh')
    sizes=np.fromiter(map(len,faces),dtype=int)
    centers=np.add.reduceat(points[np.concatenate(faces)],np.cumsum(sizes)-sizes)/sizes[:,None]
    inner=b>=0
    cell=np.zeros((_scalar(mesh.attrs['cellCount']),3))
    np.add.at(cell,a,centers)
    np.add.at(cell,b[inner],centers[inner])
    cell /= (np.bincount(a,minlength=len(cell))+np.bincount(b[inner],minlength=len(cell)))[:,None]
    return cell,a[inner],b[inner],{z:a[span] for z,(span,active) in zones.items() if not active}


def hot_regions(store, field, *, size_m, radius_m, limit=8, axis=None):
    """Bounded spherical controls centered at high neighbor jumps or reverse-flow cells."""
    if not (0<size_m<radius_m<math.inf and type(limit)==int and 1<=limit<=32):
        raise ValueError('invalid sizing bounds')
    receipt,_ = verified_solution(store,verify_fields=True)
    if any(s['stop']!='converged' for s in receipt['stages']):
        raise ValueError('trial_not_converged')
    root = store.run_dir/'solve/final'
    with h5py.File(root/'final.cas.h5') as cas,h5py.File(root/'final.dat.h5') as dat:
        xyz,a,b,_ = _cells(cas['meshes/1'])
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


def feedback_plan(parent, field=None, *, method=None, axis=None):
    integrity=parent.verify_spec_snapshot_integrity()
    if not integrity['ok'] or not (integrity.get('spec') or {}).get('mesh'):
        raise ValueError('invalid_parent_snapshot')
    spec=integrity['spec']
    cfg=spec['mesh']
    if spec['source']['kind']!='step' or not cfg['remaining_attempts']:
        raise ValueError('no_remaining_remesh_budget')
    advice=wall_feedback(parent,target=cfg['target_p95'],remaining_attempts=cfg['remaining_attempts'],max_cells=cfg['max_cells'])
    if advice['status']!='advisory':
        raise ValueError('unqualified_trial_or_cell_limit')
    factor=min(w['height_factor'] for w in advice['walls'].values())
    refined=dict(cfg,first_height_m=cfg['first_height_m']*factor,remaining_attempts=cfg['remaining_attempts']-1)
    if method is not None:
        refined['method']=method
    if field:
        if refined['method']!='gmsh-hxt-bl-poly':
            raise ValueError('local_ball_sizing_requires_explicit_gmsh_method')
        refined['refinements']=hot_regions(parent,field,size_m=cfg['min_size_m'],radius_m=2*cfg['max_size_m'],axis=axis)
    if factor==1 and refined['refinements']==cfg['refinements']:
        raise ValueError('no_refinement_needed')
    return dict(mesh=refined,case_sha256=advice['case_sha256'],data_sha256=advice['data_sha256'],
                parent_snapshot=integrity['snapshot_file_sha256'],parent_run_id=parent.run_dir.name,
                height_factor=factor,gradient_field=field,flow_axis=axis)


def compare_trials(first, second):
    results=[]
    for store in (first,second):
        receipt,source=verified_solution(store,verify_fields=True)
        spec=store.verify_spec_snapshot_integrity()['spec']
        physics={k:spec[k] for k in ('physics','boundaries','fluid','regions','operating_point','tolerances')}
        if spec['source']['dimension']!=3:
            raise ValueError('comparison_requires_3D')
        if results and physics!=baseline:
            raise ValueError('incompatible_trial_physics')
        baseline=physics
        root=store.run_dir/'solve/final'
        with h5py.File(root/'final.cas.h5') as case,h5py.File(root/'final.dat.h5') as data:
            mesh=case['meshes/1']
            _,_,_,owners=_cells(mesh)
            p=read_cell_field(data['results/1/phase-1/cells/SV_P'])
            pressure={r:float(np.mean(p[owners[spec['bindings'][r]['zone']]])) for r,bc in spec['boundaries'].items()
                      if bc['kind'].endswith(('inlet','outlet'))}
            drops={a+'->'+b:pa-pb for a,pa in pressure.items() for b,pb in pressure.items()
                   if spec['boundaries'][a]['kind'].endswith('inlet') and spec['boundaries'][b]['kind'].endswith('outlet')}
        wall=wall_feedback(store,target=spec.get('mesh',{}).get('target_p95',1.))
        results.append(dict(run=store.run_dir.name,source=source,cells=receipt['pair']['cell_count'],
            stops=[s['stop'] for s in receipt['stages']],metrics=conservation_metrics(spec,receipt['fluxes']),
            pressure_drop_pa=drops,wall_feedback=wall,fluxes=receipt['fluxes']))
    return dict(status='compared',runs=results,pressure_basis='adjacent_cell_per_boundary_face_arithmetic_mean',
                mesh_independent=False,physical_qualified=False)


def resource_envelope(runs, cells):
    samples=[]
    for run in runs:
        store=RunStore(run)
        receipt,src=verified_solution(store,verify_fields=True)
        spec=store.verify_spec_snapshot_integrity()['spec']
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
    return predict_mesh_resources(samples,samples[0]['signature'],cells)

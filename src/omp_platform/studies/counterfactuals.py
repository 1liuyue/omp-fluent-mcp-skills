"""Read-only experiment selection and paired, common-station comparisons."""
from itertools import pairwise
import math
from typing import Literal

import numpy as np
from pydantic import Field

from ..meshing.binding import committed_mesh_receipt
from ..meshing.refinement import hot_regions
from ..post.credibility import Survey, diagnose
from ..store import RunStore
from .study import checked, digest, load
from .study_report import report
from ..tx.spec_fields import _Strict


class Experiment(_Strict):
    survey: Survey
    extension_m: float | None = Field(default=None, gt=0)
    max_core_seconds: int = Field(gt=0)
    max_regions: int = Field(default=8, ge=1, le=32)
    max_jump_fraction: float = Field(ge=0, lt=1)


class Pair(_Strict):
    survey: Survey
    other_point: str
    factor: Literal['extension', 'local_sizing']
    extension_m: float = Field(default=0, ge=0)


def _point(control, definition, name, summary):
    point = definition['points'][name]
    row = summary['points'][name]
    if row['state'] != 'qualified' or ('parent_id' in point and point.get('revision',{}).get('kind')!='models'):
        raise ValueError('qualified independent cold point required: '+name)
    store = RunStore(control.run_dir.parent/point['run_id'])
    return store, checked(store), row


def priorities(row, survey, jump_fraction):
    flags = set(row['flags'])
    if 'cut_flux_inconsistent' in flags or 'section_area_change' in flags:
        return ['review_station_geometry']
    tasks = []
    if flags.intersection({'backflow', 'hydrodynamic_development_not_established', 'scalar_still_developing'}):
        tasks.append('extension')
    if survey.species and row['gradient']['over_limit_fraction'] > jump_fraction:
        tasks.append('local_sizing')
    if row['numerical_diffusion'].get('high_jump_and_pe_gt_two', 0):
        tasks.append('compare_high_order_transport')
    return tasks


def plan(control, definition, options, other=None):
    cfg = Experiment.model_validate(options)
    survey = cfg.survey
    if survey.compare:
        raise ValueError('one reference point per experiment')
    summary = report(control, definition)
    store, spec, row = _point(control, definition, survey.point, summary)
    obs = diagnose(control, definition, survey.model_dump())['points'][survey.point]
    tasks = []
    for family in summary['grids']:
        if survey.point not in family['points']:
            continue
        advice = family['feedback']
        if advice['continue']:
            tasks.append(dict(action='continue_iterations', targets=advice['continue']))
        if advice['additional_grid_required']:
            tasks.append(dict(action='extend_systematic_family', objectives=advice['actions']))
    if other:
        from .revisions import compare_controls
        models = compare_controls(control, other)
        if models['parent'] != spec['study_point'].get('parent_id'):
            raise ValueError('different model baseline')
        contrasts = models['contrasts']
    else:
        contrasts = summary.get('contrasts', [])
    mesh = (spec.get('mesh_intent') or {}).get('recipe', {})
    limits = spec['resources']
    cost = 2 * limits['wall_time_s'] * limits['cores']
    remaining = cfg.max_core_seconds
    for action in priorities(obs, survey, cfg.max_jump_fraction):
        task = dict(action=action, status='review_required')
        if action in ('extension','local_sizing') and spec['source']['kind']=='cad':
            if action=='extension' and cfg.extension_m:
                task.update(outlet=survey.outlet, translation_m=[v*cfg.extension_m for v in survey.normal],
                            upstream_m=[v+cfg.extension_m for v in survey.upstream_m], requires='independently_registered_extended_STEP')
            elif action=='local_sizing' and mesh.get('remaining_attempts') and mesh['min_size_m'] < mesh['max_size_m']:
                regions = hot_regions(store, survey.species, size_m=mesh['min_size_m'],
                                      radius_m=2*mesh['max_size_m'], limit=cfg.max_regions)
                if regions:
                    task.update(refinements=regions, requires='matched_gmsh_reference', systematic=False)
            if 'requires' in task:
                # Changing mesher would otherwise confound the local sizing comparison.
                extra = int(action=='local_sizing' and mesh['method']!='gmsh-hxt-bl-poly')
                estimate = (1+extra)*cost
                task.update(core_seconds=estimate, needs_new_reference=bool(extra),
                            status='propose' if remaining>=estimate else 'over_budget')
                if remaining>=estimate:
                    remaining -= estimate
        tasks.append(task)
    for contrast in contrasts:
        affected = [k for k,v in contrast['objectives'].items() if v['exceeds_iteration_scatter']]
        if affected:
            action = 'expand_schmidt_range' if contrast['factor']=='schmidt' else 'validate_against_independent_data'
            tasks.append(dict(action=action, objectives=affected, pair=[contrast['reference'],contrast['comparison']]))
    return dict(status='ok', reference=row['run_id'], source=obs['source'], definition_sha256=digest(definition),
                plan_sha256=digest(options), flags=obs['flags'], actions=tasks, unallocated_core_seconds=remaining,
                physical_qualified=False, execution='advisory_only; freeze new projects and obtain separate grants')


def check_factor(cfg, specs, rows, meshes):
    outlet = cfg.survey.outlet
    normal = np.asarray(cfg.survey.normal, dtype=float)
    if normal.shape!=(3,) or not np.isclose(np.linalg.norm(normal),1.,rtol=1e-8):
        raise ValueError('outward 3D unit normal required')
    extended = cfg.factor=='extension'
    if extended != (cfg.extension_m>0):
        raise ValueError('positive offset only for extension')
    if not rows[0].get('controls_sha256') or rows[0]['controls_sha256']!=rows[1].get('controls_sha256'):
        raise ValueError('missing or different reloaded solver controls')
    signatures = []
    for spec, row in zip(specs,rows,strict=True):
        if spec['source']['kind']!='cad':
            raise ValueError('paired trials require registered STEP geometry')
        mesh = spec['mesh_intent']['recipe']
        recipe = {k:v for k,v in mesh.items() if k not in ('selectors','remaining_attempts','refinements')}
        signatures.append(digest([spec['physics'],spec['materials'],spec['expanded_boundaries'],spec['topology'],spec['acceptance'],
                                  spec['execution'],spec['characteristic_length'],spec['sources'],spec['observations'],
                                  spec['study_point']['objectives'],
                                  row['resources']['signature'],row['discretization'],recipe]))
    if signatures[0]!=signatures[1]:
        raise ValueError('confounded physics, numerics, objectives or mesh policy')
    a,b = specs
    old,new = [s['mesh_intent']['recipe']['refinements'] for s in specs]
    if (a['source']['sha256']!=b['source']['sha256']) != extended:
        raise ValueError('source geometry does not match intended factor')
    if extended:
        if old!=new:
            raise ValueError('local controls changed with outlet')
    elif old or not new:
        raise ValueError('require an unrefined reference and new local controls')
    else:
        actual = meshes[1]['generator']['refinements']
        if len(actual)!=len(new) or any(r['nodes']<=0 or any(r[k]!=v for k,v in box.items())
                                       for r,box in zip(actual,new)):
            raise ValueError('unverified sizing controls')
    tol = a['mesh_intent']['recipe']['tolerance']
    for role,bc in a['expanded_boundaries'].items():
        if bc['kind']=='wall':
            continue
        x,y = [m['quality']['zones'][s['expanded_boundaries'][role]['zone']] for m,s in zip(meshes,specs)]
        delta = np.asarray(y['centroid_m'])-x['centroid_m']
        expected = normal*cfg.extension_m if role==outlet else np.zeros(3)
        if (not math.isclose(x['area_m2'],y['area_m2'],rel_tol=tol) or
                math.dist(delta,expected)>tol*math.sqrt(x['area_m2']) or
                math.dist(x['mean_normal'],y['mean_normal'])>tol):
            raise ValueError('unmatched port:'+role)
    area = meshes[0]['quality']['zones'][a['expanded_boundaries'][outlet]['zone']]['area_m2']
    expected_volume = rows[0]['volume_m3']+area*cfg.extension_m
    if not math.isclose(expected_volume,rows[1]['volume_m3'],rel_tol=tol):
        raise ValueError('unexpected volume change')


def compare(control, definition, options, other):
    cfg = Pair.model_validate(options)
    survey = cfg.survey
    if survey.compare or not other:
        raise ValueError('one reference and --compare-control required')
    definitions = [definition,load(other)]
    specs, rows, meshes = [],[],[]
    for ctl,d,name in zip((control,other),definitions,(survey.point,cfg.other_point)):
        store,spec,row = _point(ctl,d,name,report(ctl,d))
        if 'parent_id' in d['points'][name]:
            raise ValueError('independent mesh trials required')
        specs.append(spec)
        rows.append(row)
        mesh = committed_mesh_receipt(store)
        if mesh is None:
            raise ValueError('committed_mesh_missing')
        meshes.append(mesh)
    check_factor(cfg, specs, rows, meshes)
    observations = []
    for ctl,d,name,dx in zip((control,other),definitions,(survey.point,cfg.other_point),(0.,cfg.extension_m)):
        survey_options = dict(survey.model_dump(),point=name,upstream_m=[u+dx for u in survey.upstream_m])
        observations.append(diagnose(ctl,d,survey_options)['points'][name])
    a,b = observations
    n = np.asarray(survey.normal)
    shift = np.asarray(b['local']['origin_m'])-a['local']['origin_m']
    if np.linalg.norm(shift-cfg.extension_m*n)>1.e-6*math.sqrt(sum(a['local']['area_m2'])):
        raise ValueError('section origins do not align')
    result = []
    for x,y in zip(a['stations'],b['stations'],strict=True):
        if (max(x['net_discrepancy'],y['net_discrepancy'])>survey.flux_tol or
                not math.isclose(x['area_m2'],y['area_m2'],rel_tol=specs[0]['mesh']['tolerance'])):
            raise ValueError('section flux or area mismatch')
        keys = ['mean_axial_m_s','forward_kg_s','reverse_kg_s']
        if survey.species:
            keys.extend(['species_mean','uniformity'])
        delta = {k:y[k]-x[k] if None not in (y[k],x[k]) else None for k in keys}
        result.append(dict(origin_m=(np.asarray(a['local']['origin_m'])-n*x['upstream_m']).tolist(),
                           reference=x,variant=y,delta=delta))
    drops = [[x['pressure_pa']-y['pressure_pa'] for x,y in pairwise(r['stations'])] for r in observations]
    return dict(status='ok', factor=cfg.factor, plan_sha256=digest(options), stations=result,
                controls_sha256=rows[0]['controls_sha256'],
                runs=[dict(run_id=r['run_id'],mesh_sha256=r['mesh_sha256'],cells=r['cells'],wall_p95=r.get('wall_p95'),
                           source=r['source'],balance=r['balance'],flags=obs['flags'],outlet=obs['ports'][survey.outlet])
                      for r,obs in zip(rows,observations)], pressure_drop_delta_pa=[y-x for x,y in zip(*drops)],
                basis='variant minus reference; common physical planes, forward mass weighting, cell-constant cuts; remeshing uncertainty remains',
                mesh_independent=False,physical_qualified=False)

"""Rebuild study projections from bound run evidence; preserve unsuccessful rows."""
from collections import defaultdict
import json
from statistics import median

from .meshing.feedback import wall_feedback, predict_mesh_resources
from .physics import compute_gci
from .post.solve_evidence import verified_solution, evidence_check
from .post.study_metrics import measure_window
from .project.manager import ProjectError
from .security.paths import atomic_write_text, resolve_confined_path
from .store import RunStore, RunStoreError
from .study import Study, checked, digest
from .verdicts import Verdict


def sensitivity(rows, name, design):
    """Rows are in intended coarse-to-fine order; never sort away a failed refinement."""
    result = dict(mode='sensitivity_only', verdict=Verdict.UNKNOWN.value, meets_limit=None)
    if len(rows)!=3 or any(r['state']!='qualified' for r in rows):
        return dict(result, reason='three_qualified_points_required')
    if len({r['comparison_key'] for r in rows})!=1:
        return dict(result, reason='incompatible_physics_or_method')
    if any(r.get('local_refinement') for r in rows):
        return dict(result, reason='local_refinement_not_systematic')
    h = [r['h_m'] for r in rows]
    if not all(x and 0 < x < float('inf') for x in h):
        return dict(result, reason='unknown_mesh_scale')
    r21, r32 = h[1]/h[2], h[0]/h[1]
    metrics = [r['objectives'][name] for r in rows]
    values = [m['value'] for m in metrics]
    result.update(r21=r21, r32=r32, h_m=h, values=values)
    dc, df = values[1]-values[0], values[2]-values[1]
    ratio = df/dc if dc else None
    sequence = ('indeterminate' if not dc or not df else 'oscillatory_divergent' if ratio<=-1
                else 'oscillatory' if ratio<0 else 'divergent' if ratio>=1 else 'monotone')
    result.update(sequence=sequence)
    if min(r21,r32)<design.min_ratio:
        return dict(result, reason='insufficient_effective_refinement')
    if not all(m['iteration_ok'] for m in metrics):
        return dict(result, reason='iteration_not_established')
    pairs = []
    for i,(a,b) in enumerate(zip(metrics,metrics[1:])):
        allowed = design.max_iteration_fraction*abs(a['value']-b['value'])
        scatter = a['iteration_range']+b['iteration_range']
        pairs.append(dict(indices=[i,i+1],allowed=allowed,scatter=scatter,resolved=scatter<=allowed))
    result['pairs'] = pairs
    if any(not p['resolved'] for p in pairs):
        return dict(result, reason='iteration_scatter_dominates_grid_change')
    try:
        grid = compute_gci(*values,r21,r32)
    except (OverflowError,ZeroDivisionError):
        return dict(result, reason='ill_conditioned_order')
    if grid['mode']=='gci_valid':
        limit = design.objectives[name].gci_limit_pct
        grid['meets_limit'] = grid['gci_fine_pct'] <= limit
        grid['medium_meets_limit'] = grid['gci_medium_pct'] <= limit
    else:
        grid.pop('phi_ext_21',None)
    return {**result, **grid}


def feedback(triple, outcomes, *, has_finer=False):
    targets, actions = {}, {}
    for key,o in outcomes.items():
        reason = o.get('reason')
        if reason=='iteration_scatter_dominates_grid_change':
            actions[key]='continue_iterations'
            for pair in o['pairs']:
                if pair['resolved']:
                    continue
                if not pair['allowed']:
                    actions[key]='indistinguishable_review_precision'
                    continue
                for index in pair['indices']:
                    limits = targets.setdefault(triple[index],{})
                    limits[key] = min(limits.get(key,float('inf')),pair['allowed']/2)
        elif reason=='insufficient_effective_refinement':
            actions[key]='increase_spacing_ratio'
        elif reason=='local_refinement_not_systematic':
            actions[key]='separate_systematic_family'
        elif o.get('meets_limit'):
            actions[key]='hold'
        elif o.get('sequence')=='indeterminate':
            actions[key]='indistinguishable_review_precision'
        elif reason=='iteration_not_established' or 'sequence' not in o:
            actions[key]='resolve_missing_evidence'
        elif o.get('sequence')!='monotone':
            actions[key]='review_flow_and_extend_family'
        else:
            actions[key]='extend_family'
    needs = any(a.endswith('extend_family') for a in actions.values())
    return {'continue':targets,'actions':actions,'additional_grid_required':needs and not has_finer,
            'next':'continue_iterations' if targets else 'assess_next_triple' if needs and has_finer else
                   'review_before_refining' if needs else 'hold' if set(actions.values())=={'hold'} else 'review'}

def recommend(rows, triple, outcomes):
    if len(triple)!=3 or not outcomes or not all(o.get('meets_limit') for o in outcomes.values()):
        return None
    eligible = triple[1:] if all(o.get('medium_meets_limit') for o in outcomes.values()) else triple[2:]
    def cost(name):
        row = rows[name]
        sample = row['resources']
        return row['mesh_elapsed_s'] + (row.get('prior_elapsed_s',0.)+sample['elapsed_s'])*sample['signature']['cores']
    return min(eligible, key=cost)


def _evaluate(store, point, design, panels):
    spec = checked(store)
    binding = spec.get('study_point', {})
    if {k:v for k,v in binding.items() if k not in ('case_sha256','data_sha256')} != point:
        raise ValueError('point_binding_changed')
    job = store.get_kv('solve_job') or {}
    unresolved = store.has_unresolved_transactions()
    if (store.get_recovery_state() or {}).get('halted'):
        return dict(state='blocked',reason='recovery_halted')
    if unresolved:
        if any(tx['status']=='unknown-interrupted' for tx in unresolved):
            raise ValueError('unresolved_transaction')
        return dict(state='pending',reason='transaction_in_progress_or_requires_reconciliation')
    txs = store.list_transactions()
    if job.get('state')!='completed':
        last = txs[-1] if txs else {}
        return dict(state=job.get('state',last.get('status','not_run')), reason=job.get('detail') or last.get('error_json'))
    receipt, source = verified_solution(store, verify_fields=True)
    check = evidence_check(store, spec)
    tx = next(t for t in txs if t['tx_id']==source['tx_id'])
    stats = json.loads(tx['readback_json'])
    session = json.loads(tx['request_json'])['context']
    count = receipt['pair']['cell_count']
    revision = point.get('revision',{})
    variant = revision.get('kind')=='models'
    signature = dict(profile_sha256=session['capabilities']['profile_sha256'],
                     topology=spec.get('mesh',{}).get('method',spec['source']['kind']),
                     equations=spec['physics'], species=receipt['pair']['species'], precision='double',
                     cores=session['session']['cores'], warm='parent_id' in point and not variant)
    resources = dict(signature=signature,cell_count=count, elapsed_s=stats['elapsed_s'],
                     peak_sampled_rss_bytes=stats['peak_sampled_rss_bytes'],
                     disk_bytes=sum(a['size_bytes'] for a in store.list_artifacts() if a['role'] in ('final_case','final_data')))
    result = dict(state='qualified', source=source, cells=count, case_sha256=receipt['cas_sha256'],
                  data_sha256=receipt['dat_sha256'], stages=check.get('stages'), resources=resources,
                  balance=check.get('balance',{}).get('metrics'), h_m=None)
    if check['verdict']!=Verdict.EVIDENCE_COMPLETE.value:
        result.update(state='unqualified', reason=check.get('reason',check['verdict']))
    if 'mesh' in spec:
        result['local_refinement'] = bool(spec['mesh'].get('refinements'))
        owner = RunStore(store.run_dir.parent/point['parent_id']) if 'parent_id' in point else store
        mesh = next(json.loads(r['readback_json']) for r in owner.list_transactions()
                    if r['layer']=='mesh' and r['status']=='committed' and 'mesh_rel_path' in r['readback_json'])
        if mesh['cell_count']!=count:
            raise ValueError('solution_mesh_size_changed')
        quality = mesh['quality']
        result.update(h_m=(quality['volume_m3']/count)**(1/3), mesh_sha256=mesh['mesh_sha256'],
                      min_oq=quality['metrics']['min_orthogonal_quality'],volume_m3=quality['volume_m3'],
                      mesh_elapsed_s=mesh['elapsed_s'])
        if spec['regime']['turbulent']:
            feedback = wall_feedback(store, target=spec['mesh']['target_p95'])
            walls = feedback.get('walls',{})
            result['wall_p95'] = {role:w['audit']['summary']['p95'] for role,w in walls.items() if w['audit']['summary']}
            if feedback['status']!='advisory' or not walls or any(w['status']!='hold' for w in walls.values()):
                result.update(state='unqualified',reason=result.get('reason','wall_target_not_met'))
    result['discretization'] = receipt['methods']['discretization']
    audits = receipt['methods'].get('settings_audit')
    if audits:
        phases = {entry['phase'] for entry in audits}
        required = {f'stage_{i}_{side}' for i in range(len(receipt['stages'])) for side in ('start','end')}
        if (audits[0]['phase']!='post_model_setup' or audits[-1]['phase']!='final_reload'
                or not required.issubset(phases)):
            raise ValueError('incomplete_settings_audit')
        result['controls_sha256'] = digest(audits[-1]['controls'])
        parts = [json.loads(t['readback_json']) for t in txs if t['status']=='committed'
                 and t['idempotency_key'].startswith(tx['idempotency_key']+':part:')]
        if parts:
            result['monitoring'] = dict(samples=sum(len(p['batches']) for p in parts),
                                        iteration_segments=sum(bool(p['batches']) for p in parts),
                                        checkpoint_count=len(parts),checkpoint_bytes=sum(p['pair_bytes'] for p in parts))
    comparable = spec
    if revision.get('kind')=='feedback':
        comparable = checked(owner)
        signature = dict(signature,warm=False)
        parent_job = owner.get_kv('solve_job')
        result['prior_elapsed_s'] = parent_job['elapsed_s']
        if receipt['stages'][0]['initial_iteration'] != revision['parent_iteration']:
            result.update(state='unqualified',reason='restart_iteration_mismatch')
    if variant:
        result['variant'] = {k:revision[k] for k in ('turbulence','schmidt')}
        if any(v=='first-order-upwind' for v in result['discretization'].values()):
            result.update(state='unqualified',reason='first_order_model_contrast')
        methods = receipt['methods']
        if (methods.get('reloaded_sct')!=revision['schmidt'] or
                (spec['physics'].get('enhanced_wall') and not methods.get('reloaded_wall'))):
            result.update(state='unqualified',reason='transport_readback_missing')
        schemes = {('dissipation' if k in ('omega','epsilon') else k):v for k,v in methods['discretization'].items()}
        result['contrast_key'] = digest([revision['mesh_sha256'],count,schemes,methods['coupling'],
                                        signature['profile_sha256'],spec['boundaries'],spec['fluid']])
    result['comparison_key'] = digest([signature, {k:v for k,v in comparable.items() if k not in ('study_point','mesh')},
                                       receipt['methods']['discretization'],receipt['methods']['coupling']])
    if design.sampling:
        result['screening_key'] = digest([signature,spec['source']['sha256'],count,
                                          receipt['methods']['discretization'],receipt['methods']['coupling']])
    result.update(measure_window(store, spec, design, receipt, panels))
    result['port_fluxes'] = check.get('ports',{})
    return result


def calibration(rows):
    groups = defaultdict(list)
    for row in rows.values():
        if row['state']=='qualified':
            sample = row['resources']
            groups[digest(sample['signature'])].append(sample)
    output = []
    for samples in groups.values():
        signature = samples[0]['signature']
        target = max(s['cell_count'] for s in samples)
        model = predict_mesh_resources(samples,signature,target)
        model['signature'] = signature
        if len(samples)>=3 and len({s['cell_count'] for s in samples})>=3:
            # Robust affine calibration separates fixed session overhead from cell-dependent cost.
            def fit(training, key):
                slopes = [(s[key]-t[key])/(s['cell_count']-t['cell_count']) for i,s in enumerate(training)
                          for t in training[:i] if s['cell_count']!=t['cell_count']]
                slope = max(0., median(slopes))
                offset = max(0.,median(s[key]-slope*s['cell_count'] for s in training))
                return offset, slope
            model['affine'] = {}
            for key in model['observed_rate_envelope']:
                offset,slope = fit(samples,key)
                errors = []
                for i,s in enumerate(samples):
                    a,b = fit(samples[:i]+samples[i+1:],key)
                    errors.append(abs(a+b*s['cell_count']-s[key])/s[key])
                model['affine'][key] = dict(offset=offset, per_cell=slope, loo_median_relative_error=median(errors),
                                            estimate=offset+slope*target)
        output.append(model)
    return output


def report(control, definition, *, plot=False, field_display='smooth'):
    design = Study.model_validate(definition['plan'])
    rows, panels = {}, {}
    adaptive = None
    if design.adaptive_mesh:
        from .adaptive import selection
        adaptive = selection(control, definition)
    groups = defaultdict(list)
    for p in design.points:
        point = definition['points'][p.name]
        child = RunStore(resolve_confined_path(control.run_dir.parent/point['run_id'],[control.run_dir.parent]))
        images = {} if plot else None
        try:
            if child.db_path.exists():
                row = _evaluate(child,point,design,images)
            else:
                row = dict(state='waiting_parent' if p.warm_from else 'missing')
        except (OSError, ValueError, KeyError, TypeError, IndexError, RunStoreError, ProjectError) as exc:
            row = dict(state='blocked',reason=str(exc))
        rows[p.name] = dict(row, run_id=point['run_id'], scale=p.scale, variables=p.values, warm_from=p.warm_from)
        if images and row['state']=='qualified':
            panels[p.name] = images
        if adaptive and p.name not in adaptive['selected']:
            row = rows[p.name]
            probe = adaptive['probes'].get(p.name, {})
            row.update(reason=probe.get('decision', row.get('reason','not_probed')))
            if row['state'] in ('not_run','committed'):
                row['state']='not_selected'
        elif not p.warm_from and not definition.get('revision'):
            groups[tuple(sorted(p.values.items()))].append(p.name)
    revision = definition.get('revision',{})
    if revision.get('kind')=='feedback':
        from .study import load
        origin = RunStore(control.run_dir.parent/revision['control'])
        original = load(origin)
        if digest(original)!=revision['definition_sha256']:
            raise ValueError('feedback source changed')
        if len(rows)<3:
            base = report(origin,original)
            family = base['grids'][revision['options'].get('family',0)]
            for name in family['points']:
                rows.setdefault(name,base['points'][name])
        groups[tuple(sorted(design.points[0].values.items()))] = list(rows)
    grids = []
    for variables, names in groups.items():
        names.sort(key=lambda n:rows[n]['scale'],reverse=True)
        if len(names)<2:
            continue
        for i in range(max(1,len(names)-2)):
            triple = names[i:i+3]
            outcomes = {key:sensitivity([rows[n] for n in triple],key,design) for key in design.objectives}
            grids.append(dict(variables=dict(variables),points=triple,metrics=outcomes,
                              feedback=feedback(triple,outcomes,has_finer=i+3<len(names)),
                              recommended=recommend(rows,triple,outcomes)))
    qualified = sum(r['state']=='qualified' for r in rows.values())
    summary = dict(study=design.model_dump(),definition_sha256=digest(definition),points=rows,grids=grids,
                   planned=len(rows), qualified=qualified, resource_models=calibration(rows),physical_qualified=False,
                   basis='SI, steady boundary faces, absolute mass or area weights, inward-positive net flow; uniformity = 1 - weighted MAD/(2 mean); iteration range is not a bound')
    if adaptive:
        summary['mesh_selection'] = adaptive
    if revision.get('kind')=='models':
        from .revisions import contrasts
        summary['contrasts'] = contrasts(rows)
    if design.sampling:
        from .experiments import screen
        summary['screening'] = dict(screen(rows,design.sampling.goals), **definition['sampling_audit'])
    if plot:
        grant = control.get_active_grant()
        if not grant or grant['scope']=='read-only' or 'deliver' not in grant['allow_actions'] or control.has_unresolved_transactions():
            raise ValueError('control deliver grant required')
        from .viz.study import render
        summary['figures'] = render(control, summary, panels, field_display=field_display)
        target = resolve_confined_path(control.run_dir/'result/metrics/study.json',[control.run_dir])
        atomic_write_text(target,json.dumps(summary,ensure_ascii=False,allow_nan=False,indent=2)+'\n')
        control.register_artifact(path=target,role='study_report',producer='study')
    complete = qualified == (3 if adaptive else len(rows))
    return dict(status='ok' if complete else 'incomplete', **summary)

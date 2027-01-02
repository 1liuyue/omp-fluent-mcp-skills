"""Rebuild study projections from bound run evidence; preserve unsuccessful rows."""
from collections import defaultdict
import json
from statistics import median

from ..meshing.binding import verified_mesh_receipt
from ..meshing.feedback import wall_feedback, predict_mesh_resources
from ..post.facts import read_assessment_facts
from ..post.outcomes import comparison_ready, study_assessment
from ..post.solve_evidence import verified_solution, evidence_check
from ..post.study_metrics import measure_window
from ..project.manager import ProjectError
from ..security.paths import resolve_confined_path
from ..store import RunStore, RunStoreError
from .adaptive import selection
from .comparison import comparison_windows, sensitivity
from .members import member_assessment
from .study import Study, digest, load, validate_member
from ..verdicts import Verdict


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


def _evaluate(store, point, design, panels, owner, review):
    spec = store.spec
    job = store.get_kv('solve_job') or {}
    unresolved = store.has_unresolved_transactions()
    if (store.get_recovery_state() or {}).get('halted'):
        return dict(state='blocked',reason='recovery_halted')
    if unresolved:
        if any(tx['status']=='unknown-interrupted' for tx in unresolved):
            raise ValueError('unresolved_transaction')
        return dict(state='pending',reason='transaction_in_progress_or_requires_reconciliation')
    txs = store.list_transactions()
    if review['execution']['state'] != 'completed':
        last = txs[-1] if txs else {}
        return dict(state=job.get('state',last.get('status','not_run')), reason=job.get('detail') or last.get('error_json'))
    receipt, source = verified_solution(store, verify_fields=True)
    check = evidence_check(store, spec, include_figures=False)
    tx = next(t for t in txs if t['tx_id']==source['tx_id'])
    stats = json.loads(tx['readback_json'])
    session = json.loads(tx['request_json'])['context']
    count = receipt['pair']['cell_count']
    revision = point.get('revision',{})
    variant = revision.get('kind')=='models'
    signature = dict(profile_sha256=session['capabilities']['profile_sha256'],
                     topology=spec.get('mesh_intent',{}).get('recipe',{}).get('method',spec['source']['kind']),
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
    if 'mesh_intent' in spec:
        result['local_refinement'] = bool(spec['mesh_intent']['recipe'].get('refinements'))
        _, mesh = verified_mesh_receipt(owner, owner.spec)
        if mesh['cell_count']!=count:
            raise ValueError('solution_mesh_size_changed')
        quality = mesh['quality']
        result.update(h_m=(quality['volume_m3']/count)**(1/3), mesh_sha256=mesh['mesh_sha256'],
                      min_oq=quality['metrics']['min_orthogonal_quality'],volume_m3=quality['volume_m3'],
                      mesh_elapsed_s=mesh['elapsed_s'])
        if (spec['physics']['turbulence'] != 'laminar'):
            feedback = wall_feedback(store, target=spec['mesh_intent']['recipe']['target_p95'])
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
        comparable = owner.spec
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
                                        signature['profile_sha256'],spec['boundaries'],spec['materials']])
    result['comparison_key'] = digest([signature, {k:v for k,v in comparable.items() if k not in ('study_point','mesh_intent')},
                                       receipt['methods']['discretization'],receipt['methods']['coupling']])
    if design.sampling:
        result['screening_key'] = digest([signature,spec['source']['sha256'],count,
                                          receipt['methods']['discretization'],receipt['methods']['coupling']])
    result.update(measure_window(store, spec, design, receipt, panels))
    result['port_fluxes'] = check.get('ports',{})
    if design.engineering and result['state'] == 'qualified':
        from ..post.study_metrics import engineering_values
        result['engineering'] = engineering_values(design, spec, result['objectives'], check)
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
    frozen = load(control)
    if digest(frozen) != digest(definition):
        raise ValueError('study definition mismatch')
    if not plot:
        return _report(control, frozen)
    from ..store._publication import Publication

    grant = control.get_active_grant()
    if not grant or control.has_unresolved_transactions():
        raise ValueError('control deliver grant required')
    control.verify_execution_interval(grant['grant_id'], ['deliver'])
    with Publication(control, 'study', 'study', grant_id=grant['grant_id']) as pub:
        return _report(control, frozen, publication=pub, field_display=field_display)


def _feedback_family(definition, original, adaptive):
    """Replace only revised levels in the frozen source triple, never count other source grids."""
    design = Study.model_validate(original['plan'])
    selected = adaptive['selected'] if adaptive else original['points']
    index = definition['revision']['options'].get('family', 0)
    families = list(comparison_windows(design, selected))
    if index < 0 or index >= len(families):
        raise ValueError('unknown grid family')
    names = families[index][1]
    revised = definition['points']
    if len(names) != 3 or not revised.keys() <= set(names):
        raise ValueError('feedback family mismatch')
    points = {name: revised.get(name, original['points'][name]) for name in names}
    requests = {p['name']: p for p in original['plan']['points']}
    requests.update({p['name']: p for p in definition['plan']['points']})
    return dict(definition, plan=dict(definition['plan'], points=[requests[n] for n in names]), points=points)


def _check_study_panels(recipe, rows, panels):
    """Verify built-in plots against member observations, independent of figure hashes."""
    if "intent_sha256" in recipe:
        # Declared member figures are checked by _audit_entries with the source bindings below.
        if recipe.get("measurement_version") is None:
            raise ValueError("study_figure_measurements_missing")
        return
    members = recipe["sources"]
    if "objective" in recipe:
        ids = recipe.get("panel_ids", [])
        name = recipe.get("face_objective")
        if len(ids) != len(members) or set(ids) != set(members) or not name or not panels:
            raise ValueError("study_figure_panels_missing")
        ranges = [[float(min(panels[k][name][1])), float(max(panels[k][name][1]))] for k in ids]
        if ranges != recipe.get("panel_ranges"):
            raise ValueError("study_figure_range_mismatch")
        return
    values = recipe.get("objective_panels")
    if not values or not values.keys() <= recipe["objectives"].keys():
        raise ValueError("study_figure_panels_missing")
    for name, panel in values.items():
        if panel.keys() != members.keys():
            raise ValueError("study_figure_panels_missing")
        for k, claimed in panel.items():
            history = rows[k]["history"]
            sample = rows[k]["objectives"][name]
            window = [step["values"][name] for step in history]
            if (digest(recipe["measurements"][k]) != digest(history) or claimed !=
                    dict(value=sample["value"], unit=sample["unit"], minimum=min(window), maximum=max(window))):
                raise ValueError("study_figure_measurement_mismatch")


def _check_figures(publication, rows, figures, panels=None):
    """B4 pins the bytes. Also bind every plotted source to a qualified row of this study."""
    from ..viz.audit import _audit_entries
    from ..viz.publication import MANIFEST

    manifest = publication.stage / MANIFEST
    data = json.loads(manifest.read_bytes())
    hashes = {entry['rel_path']: entry['sha256'] for entry in publication.files}

    def staged_hash(path, compute):
        return hashes.get(path.relative_to(publication.stage).as_posix())

    audit = _audit_entries(manifest.parent, data, file_digest=staged_hash)
    if (data.get('kind') != 'study' or data.get('schema_version') != 2
            or data.get('run_id') != publication.store.run_dir.name or audit['verdict'] == Verdict.FAIL.value
            or len(data['figures']) != len(figures)):
        raise ValueError('study_figure_manifest_mismatch')
    expected = {name: {k: row[k] for k in ('run_id', 'case_sha256', 'data_sha256')}
                for name, row in rows.items() if row['state'] == 'qualified'}
    plotted = set()
    directory = publication.store.run_dir / MANIFEST
    for entry, figure in zip(data['figures'], figures, strict=True):
        if (entry.get('qc_verdict') != Verdict.EVIDENCE_COMPLETE.value or figure['sha256'] != entry['image_sha256']
                or ('svg_rel_path' not in entry and figure.get('svg') is not None)
                or any(figure[k] != str(directory.parent / entry[k + '_rel_path'])
                       for k in ('image', 'recipe', 'pdf', 'svg') if k + '_rel_path' in entry)
                or any(hashes.get('result/figures/' + name) != sha
                       for name, sha in entry.get('supplement_sha256', {}).items())):
            raise ValueError('study_figure_output_mismatch')
        recipe = json.loads((manifest.parent / entry['recipe_rel_path']).read_bytes())
        if "products" in entry:
            products = [dict(product_id=p["product_id"],role=p["role"],caption=p["caption"])
                        for p in entry["products"]]
            if (figure.get("products") != products or figure.get("analysis_sha256") != entry["analysis_sha256"]
                    or entry.get("measurement_version") != 2):
                raise ValueError("study_product_mismatch")
        sources = recipe.get('sources')
        if (not sources or any(expected.get(k) != source for k, source in sources.items())
                or recipe['solution_sha256'] != digest([s['data_sha256'] for s in sources.values()])
                or recipe['case_sha256'] != digest([s['case_sha256'] for s in sources.values()])):
            raise ValueError('study_figure_source_mismatch')
        _check_study_panels(recipe, rows, panels)
        plotted.update(sources)
    if plotted != expected.keys():
        raise ValueError('study_figure_coverage_mismatch')


def _report(control, definition, *, publication=None, field_display='smooth'):
    design = Study.model_validate(definition['plan'])
    adaptive = selection(control, definition) if design.adaptive_mesh else None
    revision = definition.get('revision', {})
    comparison = definition
    origin = original = prior_selection = None
    if revision:
        origin = RunStore(control.run_dir.parent / revision['control'])
        original = load(origin)
        if digest(original) != revision['definition_sha256']:
            raise ValueError('revision source changed')
        if original['plan'].get('adaptive_mesh'):
            prior_selection = selection(origin, original)
            if prior_selection['state'] != 'ready':
                raise ValueError('revision mesh selection incomplete')
        if revision['kind'] == 'feedback':
            comparison = _feedback_family(definition, original, prior_selection)

    family = design if comparison is definition else Study.model_validate(comparison['plan'])
    selected = adaptive['selected'] if adaptive else comparison['points']
    rows, panels, reviews, observed = {}, {}, {}, {}

    def observe(run_id):
        if run_id not in observed:
            runs = control.run_dir.parent
            child = RunStore(resolve_confined_path(runs / run_id, [runs]))
            observed[run_id] = (child, read_assessment_facts(child, depth='full', include_history=True)
                                if child.db_path.exists() else None)
        return observed[run_id]

    for p in family.points:
        point = comparison['points'][p.name]
        child, facts = observe(point['run_id'])
        images = {} if publication is not None else None
        if facts is None:
            row = dict(state='waiting_parent' if p.warm_from else 'missing')
        else:
            owner = control if p.name in definition['points'] else origin
            validate_member(owner, point, facts)
            source = observe(point['parent_id'])[1] if 'parent_id' in point else facts
            # Comparison errors do not erase a failed numerical check or a committed Job.
            review = reviews[p.name] = member_assessment(child, facts=facts)
            if p.name not in selected:
                probe = adaptive['probes'].get(p.name, {})
                row = dict(state='not_selected', reason=probe.get('decision', 'not_probed'))
            else:
                try:
                    row = _evaluate(facts, point, design, images, source, review)
                except (OSError, ValueError, KeyError, TypeError, IndexError, RunStoreError, ProjectError) as exc:
                    row = dict(state='blocked', reason=str(exc))
            if row['state'] == 'qualified' and not comparison_ready(review):
                row.update(state='unqualified', reason='current_evidence_unverified')
            if publication is not None and row['state'] == 'qualified':
                child.require_task_not_stopped(facts.anchor)
        if row['state'] != 'qualified':
            row.pop('engineering', None)
        rows[p.name] = dict(row, run_id=point['run_id'], scale=p.scale, variables=p.values, warm_from=p.warm_from)
        if images and row['state'] == 'qualified':
            panels[p.name] = images

    def guard():
        if (digest(load(control)) != digest(definition) or adaptive and selection(control, definition) != adaptive
                or prior_selection and selection(origin, original) != prior_selection):
            raise ValueError('study_basis_changed')
        for run_id, (child, facts) in observed.items():
            if facts is None:
                if child.db_path.exists():
                    raise ValueError('study_basis_changed')
                continue
            if facts.changed_dependencies(child) & {'numerical', 'inputs', 'report_content'}:
                raise ValueError('study_basis_changed')
            if publication is not None and publication.dependencies['points'].get(run_id, {}).get('state') == 'qualified':
                child.require_task_not_stopped(facts.anchor)
        for name, point in comparison['points'].items():
            _, facts = observed[point['run_id']]
            if facts is not None:
                validate_member(control if name in definition['points'] else origin, point, facts)

    grids = []
    for variables, triple, has_finer in comparison_windows(family, selected):
        samples = [rows[n] for n in triple]
        outcomes = {key: sensitivity(samples, key, design) for key in design.objectives}
        grids.append(dict(variables=variables, points=triple, metrics=outcomes,
                          feedback=feedback(triple, outcomes, has_finer=has_finer),
                          recommended=recommend(rows, triple, outcomes)))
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
    if publication is not None:
        from ..viz.publication import stage_json
        from ..viz.study import render
        publication.guard = publication.installed_guard = guard
        publication.dependencies = dict(definition_sha256=summary['definition_sha256'],
            selection_sha256=digest(adaptive or prior_selection) if adaptive or prior_selection else None,
            sources={key: facts.basis()['report_content'] for key, (_, facts) in observed.items() if facts},
            points={r['run_id']: {k: r.get(k) for k in ('state', 'case_sha256', 'data_sha256', 'source', 'mesh_sha256')}
                    for r in rows.values()})
        before = digest(summary)
        figures = render(control, summary, panels, field_display=field_display, publication=publication)
        if digest(summary) != before:
            raise ValueError('study_basis_changed')
        _check_figures(publication, rows, figures, panels)
        if design.engineering:
            import csv
            rel = 'result/metrics/engineering.csv'
            target = publication.stage / rel
            target.parent.mkdir(exist_ok=True, parents=True)
            with target.open('w', encoding='utf-8-sig', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(['point', 'metric', 'state', 'value', 'unit', 'reason', 'source_sha256'])
                for point_name, row in rows.items():
                    for name, sample in row.get('engineering', {}).items():
                        writer.writerow([point_name, name, sample['state'], sample.get('value'),
                                         sample.get('unit'), sample.get('reason'), row['data_sha256']])
            publication.add(rel, 'study_metric')
        summary['figures'] = figures
        stage_json(control, publication, 'result/metrics/study.json', 'study_report', summary)
    complete = bool(selected) and qualified == len(selected) and (not adaptive or adaptive['state'] == 'ready')
    # Add volatile projections after the pinned study report has been serialized.
    for name, row in rows.items():
        if name in reviews:
            row['assessment'] = reviews[name]
        row.update(selected=name in selected, comparison_eligible=name in selected and row['state'] == 'qualified')
    assessment = study_assessment(rows, grids=grids, definition=comparison, selection=adaptive)
    from .members import member_usage
    usage = member_usage(observed[p['run_id']][0] for p in comparison['points'].values())
    if publication is not None:
        publication.commit()
    else:
        guard()
    return dict(status='ok' if complete else 'incomplete', report_generated=True, assessment=assessment,
                usage=usage, **summary)

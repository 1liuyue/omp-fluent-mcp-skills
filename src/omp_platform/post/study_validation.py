"""Grid-convergence and independent theory/experiment checks over verified Run evidence.

No Fluent sessions are launched and caller metrics are never accepted in place of
hashed Run receipts. Three cold regional runs share the same frozen physics and
phase-to-metric definitions, varying only the declared mesh family and cell count.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path

from ..physics.scales import classify_gci_sequence, compute_gci, evaluate_gci_iteration_pairs
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.case_spec_ir import is_finite_number
from ..tx.binding import verify_recorded_preview
from ..tx.engineering import FIELDS
from ..tx.regional_setup import regional_contract
from ..tx.spec_compiler import _unique_fields
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .facts import read_assessment_facts
from .outcomes import comparison_ready, study_assessment
from .regional_balance import thermal_balance
from .solve_evidence import evidence_check, verified_solution


def _metric_lookup(contract, name):
    if name in contract['metrics']:
        metric = contract['metrics'][name]
        field = metric['field']
        if field not in FIELDS:
            raise ValueError('unknown_metric_field:' + field)
        return field, FIELDS[field]
    if 'engineering' in contract and name in contract['engineering']['derived']:
        row = contract['engineering']['derived'][name]
        return 'derived', row['unit']
    raise ValueError('unfrozen_study_metric:' + name)


def _iteration_span(receipt, spec, name, final):
    """Use one complete, uninterrupted terminal window from the last stage."""
    size = spec['solution']['stages'][-1]['monitor']['window']
    stages = receipt.get('stages')
    if (not isinstance(stages, list) or not stages or not isinstance(stages[-1], dict)
            or len(stages) != len(spec['solution']['stages'])):
        return None
    batches = stages[-1].get('batches')
    if type(size) is not int or size < 1 or not isinstance(batches, list) or len(batches) < size:
        return None
    differences = []
    for index, batch in enumerate(batches[-size:]):
        if not isinstance(batch, dict) or batch.get('decision') == 'recover' or (index and batch.get('window_reset')):
            return None
        values = batch.get('observables')
        if not isinstance(values, dict) or not is_finite_number(values.get(name)):
            return None
        differences.append(abs(values[name] - final))
    span = max(differences)
    return span if is_finite_number(span) else None


def _run_observation(run, name):
    store = RunStore(run)
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity['ok'] or not integrity.get('spec'):
        raise ValueError('unverified_spec_snapshot')
    spec = integrity['spec']
    check = evidence_check(store, spec)
    if check['verdict'] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError('unqualified_run_evidence:' + check.get('reason', check['verdict']))
    receipt, source = verified_solution(store, verify_fields=True)
    return _observation(store, spec, receipt, source, check['regional'], name)


def _regional_observations(facts, review, point=None):
    """Use B2.2's full contact, stability and balance replay; require a bound terminal B5 solve."""
    if not comparison_ready(review):
        return {}, 'unqualified_run_evidence'
    spec = facts.spec
    if spec.get('execution') != 'regional_solve':
        return {}, 'regional_solve_required'
    receipt, source = verified_solution(facts, verify_fields=True)
    if source['tx_id'] != review['transaction_integrity']['terminal_tx_id']:
        return {}, 'regional_terminal_mismatch'
    tx = next(t for t in facts.transactions if t['tx_id'] == source['tx_id'])
    request = json.loads(tx['request_json'])
    bound = verify_recorded_preview(facts, tx, request, facts.anchor) and request['context'].get('binding_sha256')
    source_sha = json.loads(tx['readback_json'])['source_sha256']
    mesh = (point or {}).get('mesh_derivation') or {}
    if ('cell_count' in mesh and mesh['cell_count'] != receipt['pair']['cell_count']
            or 'sha256' in mesh and mesh['sha256'] != source_sha):
        return {}, 'regional_mesh_source_mismatch'
    # The full assessment already checked CFF and the contact law. Recover the same
    # monitor values and derived expressions from its pinned terminal receipt.
    regional = thermal_balance(regional_contract(spec), receipt['fluxes'], energy_enabled=spec['physics']['energy'])
    if not regional['observables']:
        return {}, 'missing_verified_metric'
    observations = {}
    for name in regional['observables']:
        obs = _observation(facts, spec, receipt, source, regional, name)
        obs['source_sha256'] = source_sha
        observations[name] = obs
    return observations, None if bound else 'legacy_execution_binding_unverified'


def _observation(store, spec, receipt, source, regional, name):
    values = regional['observables']
    field, unit = _metric_lookup(spec, name)
    if name in spec['metrics']:
        metric = spec['metrics'][name]
        if metric['scope'] == 'region' and metric['field'] in (
            'temperature_k', 'volume_m3', 'source_power_w', 'temperature_integral_k_m3'
        ):
            role = metric['role']
            row = regional['regions'][role]
            field_map = {'min':'min_k', 'max':'max_k', 'volume_average':'volume_average_k',
                         'integral':'volume_m3' if metric['field'] == 'volume_m3' else 'volume_average_k'}
            if metric['field'] == 'source_power_w':
                value = regional['source_power_w'][role]
            elif metric['field'] == 'temperature_integral_k_m3':
                value = row['volume_average_k'] * row['volume_m3']
            else:
                value = row[field_map[metric['reduction']]]
            if not math.isclose(value, values[name], rel_tol=1e-9, abs_tol=1e-12):
                raise ValueError('region_metric_replay_mismatch:' + name)
        else:
            value = values[name]
    else:
        value = values[name]
    if not is_finite_number(value):
        raise ValueError('nonfinite_study_value')
    # Effective representative spacing h proportional to (volume / cells)^(1/d).
    volume_sum = math.fsum(row['volume_m3'] for row in regional['regions'].values())
    cells = receipt['pair']['cell_count']
    dim = spec['source']['dimension']
    if not is_finite_number(volume_sum) or volume_sum <= 0 or type(cells) is not int or cells <= 0:
        raise ValueError('invalid_regional_mesh_size')
    h = (volume_sum / cells) ** (1.0 / dim)
    tx = next(row for row in store.list_transactions() if row['tx_id'] == source['tx_id'])
    span = _iteration_span(receipt, spec, name, value)
    # Zone numbers may change after remeshing. Roles and their named targets must agree.
    zones = {role: binding['zone'] for role, binding in spec.get('bindings', {}).items()}
    signature = dict(dimension=dim, physics=spec['physics'], materials=spec['materials'],
                     regions=spec['regions'], region_bindings=spec['region_bindings'],
                     interfaces=spec['interfaces'], interface_bindings=spec['interface_bindings'],
                     boundaries=spec['boundaries'], bindings=zones, sources=spec.get('sources'),
                     metrics=spec['metrics'], periodic_pairs=spec.get('periodic_pairs'),
                     named_expressions=spec.get('named_expressions'), udf=spec.get('udf'),
                     porous=spec.get('porous'), engineering=spec.get('engineering'),
                     source=dict(dimension=dim, planar_depth_m=spec['source'].get('planar_depth_m')),
                     metric=name, field=field, unit=unit)
    return dict(run_dir=str(store.run_dir), run_id=store.get_run_meta(flush_projections=False)['run_id'],
                tx_id=source['tx_id'], receipt_sha256=source['receipt_sha256'],
                cas_sha256=receipt['cas_sha256'], dat_sha256=receipt['dat_sha256'],
                cells=cells, h_m=h, value=value, unit=unit, field=field,
                iteration_range=span, iteration_ok=span is not None, signature=signature, tx_preview=tx['preview_sha256'])


def three_mesh_gci(runs, metric, *, gci_limit_pct=5.0, min_ratio=1.1, max_iteration_fraction=.25):
    """Order three cold verified regional runs coarse to fine by cell count.

    Never sorts an arbitrary collection when sizes are insufficiently separated.
    """
    if len(runs) != 3:
        raise ValueError('Three explicit runs required')
    rows = [_run_observation(Path(run), metric) for run in runs]
    return _grid_result(rows, gci_limit_pct=gci_limit_pct, min_ratio=min_ratio,
                        max_iteration_fraction=max_iteration_fraction)


def _grid_result(rows, *, gci_limit_pct, min_ratio=1.1, max_iteration_fraction=.25):
    if (len(rows) != 3 or not all(map(is_finite_number, (gci_limit_pct, min_ratio, max_iteration_fraction)))
            or gci_limit_pct <= 0 or min_ratio <= 1 or not 0 < max_iteration_fraction < 1):
        raise ValueError('Three explicit runs and positive GCI thresholds required')
    if any('source_sha256' in r for r in rows) and len({r['source_sha256'] for r in rows}) != 3:
        raise ValueError('duplicate_grid_source')
    if len({json.dumps(r['signature'], sort_keys=True) for r in rows}) != 1:
        raise ValueError('incompatible_physics_or_metric_across_grids')
    rows.sort(key=lambda row: row['cells'])
    if len({r['cells'] for r in rows}) != 3 or not (rows[0]['h_m'] > rows[1]['h_m'] > rows[2]['h_m'] > 0):
        raise ValueError('non_monotone_mesh_sizes')
    values = [r['value'] for r in rows]
    h = [r['h_m'] for r in rows]
    r21, r32 = h[1] / h[2], h[0] / h[1]
    result = dict(coarse_to_fine=rows, r21=r21, r32=r32, h_m=h, values=values,
                  mode='sensitivity_only', verdict=Verdict.UNKNOWN.value, meets_limit=None)
    if min(r21, r32) < min_ratio:
        return dict(result, reason='insufficient_refinement_ratio')
    if any(r.get('iteration_ok') is not True or not is_finite_number(r.get('iteration_range'))
           or r['iteration_range'] < 0 for r in rows):
        return dict(result, reason='missing_iteration_evidence')
    result['sequence'] = classify_gci_sequence(values[0], values[1], values[2])
    pairs = evaluate_gci_iteration_pairs(
        values, [r['iteration_range'] for r in rows], max_iteration_fraction,
        index_key='pair', allowed_key='allowed_change',
    )
    result['iteration_pairs'] = pairs
    if not all(p['resolved'] for p in pairs):
        return dict(result, reason='iteration_scatter_dominates_grid_change')
    try:
        grid = compute_gci(values[0], values[1], values[2], r21, r32)
    except (OverflowError, ZeroDivisionError):
        return dict(result, reason='ill_conditioned_order')
    if grid['mode'] != 'gci_valid':
        grid.pop('phi_ext_21', None)
        return dict(result, **grid)
    fine = grid['gci_fine_pct'] <= gci_limit_pct
    medium = grid['gci_medium_pct'] <= gci_limit_pct
    return dict(result, **grid, meets_limit=fine and medium, fine_meets_limit=fine, medium_meets_limit=medium,
                gci_limit_pct=gci_limit_pct, grid_indices_order='rows_are_sorted_by_increasing_cell_count')


def independent_validation(expected, *, theory=True):
    """Compare frozen theory or experimental records against verified Run values."""
    return _compare(expected, lambda row: _run_observation(Path(row['run']), row['metric']), registered=False)


def _compare(expected, observe, *, registered):
    results = []
    for row in expected:
        target = row['target']
        if not is_finite_number(target) or row['source_type'] not in ('experiment', 'theory', 'literature', 'benchmark'):
            raise ValueError('Invalid external target or source')
        absolute, relative = row.get('abs_tol', 0.), row.get('rel_tol', 0.)
        if (not is_finite_number(absolute) or not is_finite_number(relative) or min(absolute, relative) < 0
                or not (absolute or relative)):
            raise ValueError('Positive finite validation tolerances required')
        tolerance = max(absolute, relative * abs(target))
        if not is_finite_number(tolerance):
            raise ValueError('Invalid external tolerance')
        obs = observe(row)
        check = dict(metric=row['metric'], unit=row['unit'], reference=target, source_type=row['source_type'],
                     tolerance=tolerance, run_dir=str(row['run']))
        if obs is None:
            results.append(dict(check, simulated=None, ok=None, reason='missing_verified_metric'))
            continue
        if obs['unit'] != row['unit']:
            raise ValueError('validation_unit_mismatch:' + row['metric'])
        diff = abs(obs['value'] - target)
        results.append(dict(check, run_id=obs['run_id'], simulated=obs['value'], abs_error=diff,
                            rel_error=diff / abs(target) if target else None, ok=diff <= tolerance))
    experiment = any(row['source_type'] == 'experiment' for row in results)
    verified = experiment and registered
    verdict = Verdict.UNKNOWN.value
    if any(row['ok'] is False for row in results):
        verdict = Verdict.FAIL.value
    elif results and all(row['ok'] for row in results) and (not experiment or verified):
        verdict = MECHANICAL_MAX_VERDICT.value
    return dict(verdict=verdict, checks=results, credibility_level=3 if verified else 2,
                max_verdict=MECHANICAL_MAX_VERDICT.value,
                limitation=None if verified else '无已核实的现场实验来源，验证等级封顶 Level 2。')


def _reference(project, path, digest):
    if project is None or not path.is_relative_to(project / 'inputs/reference'):
        return False
    manifest = resolve_confined_path(project / 'inputs/input_manifest.json', [project], must_exist=True)
    entries = json.loads(manifest.read_bytes(), object_pairs_hook=_unique_fields)['entries']
    matches = [entry for entry in entries if entry['rel_path'] == path.relative_to(project).as_posix()]
    if len(matches) != 1 or matches[0]['category'] != 'reference' or matches[0]['sha256'] != digest:
        raise ValueError('study_reference_changed')
    return True


@contextmanager
def _comparison_members(project, paths, spec):
    """Cross-project regional points always use the original control and terminal member pins."""
    from ..studies.members import member_identity
    from ..studies.regional_study import _regional_group

    if RunStore(paths[0]).get_kv('regional_study'):
        with _regional_group(paths, project) as (publication, rows):
            if publication:
                for key in ('plan_sha256', 'definition_sha256'):
                    if key in spec and spec[key] != publication[key]:
                        raise ValueError('regional_plan_changed')
                yield publication, [(row, store, facts, selected) for row, _, store, facts, _, selected in rows]
                return
    members = []
    for path in paths:
        store = RunStore(path)
        facts = read_assessment_facts(store, depth='full', include_history=True)
        identity = member_identity(store, facts.anchor)
        row = dict(run_dir=str(path), run_id=identity['run_id'], identity=identity)
        members.append((row, store, facts, True))
    if any(row['identity']['study_id'] for row, _, _, _ in members) and not all(
            store.get_kv('regional_study') for _, store, _, _ in members):
        raise ValueError('study_membership_mismatch')
    yield None, members
    for row, store, facts, _ in members:
        if member_identity(store) != row['identity'] or facts.recheck(store):
            raise ValueError('study_member_changed')


def _comparison_paths(spec, project, path):
    entries = spec['runs'] if spec['kind'] == 'gci' else [check['run'] for check in spec['checks']]
    if not entries or spec['kind'] == 'gci' and len(entries) != 3:
        raise ValueError('explicit_study_members_required')
    paths = []
    for entry in entries:
        run = Path(entry)
        if project is not None:
            run = resolve_confined_path(run if run.is_absolute() else project / run, [project.parent], must_exist=True)
            if run.parent.parent.parent != project.parent:
                raise ValueError('study_run_outside_project')
        else:
            # An unregistered document does not grant discovery rights outside its directory.
            run = resolve_confined_path(run, [path.parent], must_exist=True)
        if run.parent.name != 'runs' or not (run / '.evidence/state.db').is_file():
            raise ValueError('study_run_outside_project')
        if spec['kind'] == 'validation' and paths and run == paths[-1]:
            continue
        if run in paths:
            raise ValueError('duplicate_or_reordered_study_member')
        paths.append(run)
    return paths


def validate_registered(study, document_path, *, sha256=None, gci_limit_pct=5.0):
    """Offline comparison. Arbitrary local documents can describe numbers, not a frozen study."""
    from ..studies.members import member_assessment
    from ..studies.regional_study import _check_requested_member

    project = Path(study).resolve(strict=True) if study else None
    control_run = project if project is not None and project.parent.name == 'runs' else None
    if control_run is not None:
        project = control_run.parent.parent
    path = (resolve_confined_path(document_path, [project], must_exist=True) if project
            else Path(document_path).resolve(strict=True))
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if sha256 is not None and digest != sha256:
        raise ValueError('study_validation_document_changed')
    spec = json.loads(raw, object_pairs_hook=_unique_fields)
    kind = spec['kind']
    if kind not in ('gci', 'validation'):
        raise ValueError('unknown_validation_kind')
    registered = _reference(project, path, digest)
    paths = _comparison_paths(spec, project, path)
    if control_run is not None and control_run not in paths:
        raise ValueError('study_run_mismatch')
    if project and any(p.parent.parent != project for p in paths) and not (registered or sha256):
        raise ValueError('explicit_cross_project_binding_required')
    with _comparison_members(project, paths, spec) as (publication, members):
        pins = [dict(run_dir=row['run_dir'], identity=row['identity']) for row, _, _, _ in members]
        if 'members' in spec and spec['members'] != pins:
            raise ValueError('study_member_changed')
        if not publication and 'members' not in spec and project and any(p.parent.parent != project for p in paths):
            raise ValueError('study_run_outside_project')
        if not publication and ('definition_sha256' in spec or 'plan_sha256' in spec):
            raise ValueError('study_definition_unverified')
        independent = not publication and all(
            row['identity']['member_id'] and not row['identity']['study_id'] and not store.get_kv('regional_study')
            for row, store, _, _ in members)
        single = registered and independent and len(pins) == 1 and not publication
        bound = bool(project and (registered or sha256) and (publication or ('members' in spec and independent)))
        expected = {store.run_dir: row for row, store, _, _ in members}
        observed, states = {}, []
        for index, (row, store, facts, selected) in enumerate(members):
            state = dict(run_dir=row['run_dir'], run_id=row['run_id'], selected=selected, identity=row['identity'],
                         comparison_eligible=False, state='not_selected')
            states.append(state)
            if not selected:
                continue
            review = member_assessment(store, facts=facts)
            point = publication['definition']['origin']['plan']['points'][index] if publication else None
            observations, reason = _regional_observations(facts, review, point)
            state.update(assessment=review, reason=reason, state='unqualified' if reason else 'qualified',
                         comparison_eligible=not reason)
            if observations:
                example = next(iter(observations.values()))
                state['source'] = {k: example[k] for k in ('source_sha256', 'tx_preview', 'tx_id',
                                                           'receipt_sha256', 'cas_sha256', 'dat_sha256')}
            observed[store.run_dir] = observations
        complete = (bound or single) and all(row['comparison_eligible'] for row in states)
        if kind == 'gci':
            metric = spec['metric']
            if publication:
                plan = publication['definition']['origin']['plan']
                if (plan['gci_metric'] and (plan['gci_metric'] != metric or gci_limit_pct > plan['gci_limit_pct'])
                        or spec.get('min_ratio', 1.1) < 1.1 or spec.get('max_iteration_fraction', .25) > .25):
                    raise ValueError('regional_gci_request_mismatch')
            rows = [observed[p][metric] for p in paths if metric in observed[p]]
            if len(rows) == 3:
                result = _grid_result(rows, gci_limit_pct=gci_limit_pct, min_ratio=spec.get('min_ratio', 1.1),
                                      max_iteration_fraction=spec.get('max_iteration_fraction', .25))
            else:
                result = dict(mode='sensitivity_only', verdict=Verdict.UNKNOWN.value, meets_limit=None,
                              reason='requires_three_qualified_meshes')
            if not complete and result['meets_limit'] is True:
                result.update(meets_limit=None, reason='unverified_study_membership')
            goal = result['meets_limit']
        else:
            seen = set()

            def observe(check):
                run = Path(check['run'])
                run = ((project or path.parent) / run).resolve(strict=True)
                _check_requested_member(check, expected[run], publication)
                key = run, check['metric'], check['source_type']
                if key in seen:
                    raise ValueError('duplicate_study_check')
                seen.add(key)
                return observed[run].get(check['metric'])

            result = _compare(spec['checks'], observe, registered=registered and complete)
            if not complete and result['verdict'] == MECHANICAL_MAX_VERDICT.value:
                result.update(verdict=Verdict.UNKNOWN.value, reason='unverified_study_membership')
            goal = {MECHANICAL_MAX_VERDICT.value: True, Verdict.FAIL.value: False}.get(result['verdict'])
        assessment = study_assessment({member[0].get('name', state['run_dir']): state
                                       for member, state in zip(members, states, strict=True)})
        if bound:
            if assessment['research_goal_met'] is False:
                goal = False
            else:
                assessment['research_goal_met'] = goal
        else:
            goal = None
        if sha256_file(path) != digest or registered != _reference(project, path, digest):
            raise ValueError('study_validation_document_changed')
        return dict(result, document_sha256=digest, document=str(path), runs_mutated=False, members=states,
                    registered_reference=registered, planned=len(states), selected=len(paths),
                    group_met=goal, assessment=assessment,
                    definition_sha256=publication['definition_sha256'] if publication else None)

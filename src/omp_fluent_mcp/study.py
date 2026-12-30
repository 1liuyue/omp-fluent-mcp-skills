"""CLI orchestration over existing mesh Saga and isolated solve Worker."""
import json
import subprocess

from omp_platform.jobs.supervision import resource_limits
from omp_platform.jobs import BatchSubprocessRunner
from omp_platform.post.assessment import assess_run
from omp_platform.post.outcomes import assess_point, points_completed, study_assessment, wire_result
from omp_platform.tx.admission import execution_actions
from omp_platform.project.manager import ProjectError
from omp_platform.store import RunStore, RunStoreError, grant_allows
from omp_platform.store._lineage import pending_member
from omp_platform.studies.members import member_identity, member_usage
from omp_platform.studies.study import create, digest, load, materialize, validate_member
from pyfluent_mcp_compat.server import OmpMcpServer

from .advancement import admit_member, advance_job, advancing, interrupted_completion
from .cli_ops import admit_task, prepare_task_cad


def dispatch(control, point, action, resume):
    definition = load(control)
    if point not in definition['points'].values() or action not in ('probe', 'run'):
        raise ValueError('unexpected_design_point')
    path = control.run_dir.parent / point['run_id']
    with advancing(path):
        store = RunStore(path)
        # Historical completion remains readable even if new membership cannot be issued.
        if not store.db_path.is_file() or pending_member(store) or not store.has_committed_solution():
            store = materialize(control, point)
        return _dispatch(control, point, store, action, resume)


def _dispatch(control, point, store, action, resume):
    run = store.run_dir
    spec = validate_member(control, point, store)
    job = store.get_kv('solve_job')
    if job and job['state'] == 'completed':
        return assess_point(store)
    if interrupted := interrupted_completion(store, job):
        return interrupted
    if store.has_unresolved_transactions() or (store.get_recovery_state() or {}).get('halted'):
        raise ValueError('unresolved_or_halted')
    # Study --resume never converts a solver rollback into an unattended retry.
    may_resume = resume and job and (job['state'] == 'resumable' or job['state'] == 'blocked'
                                     and not any(t['layer'] == 'solve' for t in store.list_transactions()))
    if job and job['state'] != 'queued' and not may_resume:
        return _progress(store, job)
    pin = member_identity(store, required=True)

    def recheck():
        if pin != member_identity(store, required=True):
            raise ValueError('study_member_changed')
        validate_member(control, point, store)

    server = OmpMcpServer(backend_mode='pyfluent', allowed_roots=[run.parent.parent])

    def call(name, **kw):
        result = server.call_tool(name, dict(run_dir=str(run), **kw))
        if result['status'] not in ('ok', 'preview', 'committed'):
            raise ValueError(result.get('error') or result.get('error_code') or result['status'])
        return result

    if spec.get('mesh_intent') and 'parent_id' not in point and not job:
        rows = [r for r in store.list_transactions() if r['layer']=='mesh']
        if not rows:
            admit_member(store, None, recheck, operation='mesh')
            if action=='probe':
                from omp_platform.jobs.supervision import check_budget
                check_budget(run, resource_limits(spec), 0, admission=True)
            if spec['source']['kind'] == 'cad':
                prepare_task_cad(run)
            call('set_workflow_phase', layer='mesh')
            patch = {'build_mesh':True}
            preview = call('cfd_transaction', patch=patch, dry_run=True)
            call('cfd_transaction', patch=patch, preview_sha256=preview['preview_sha256'], idempotency_key=point['key'])
    if action == 'probe':
        from omp_platform.meshing.binding import audit_mesh_receipt
        from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
        proof = audit_mesh_receipt(store, spec)
        if proof['verdict'] != MECHANICAL_MAX_VERDICT.value:
            raise ValueError('mesh_handoff_required:' + proof['reason'])
        recheck()
        return dict(state='meshed', run=str(run), mesh=proof)

    interval = admit_member(store, job, recheck)
    grant = store.get_active_grant()
    if not grant_allows(grant):
        raise RunStoreError('execution_interval_changed')

    def queue(operation):
        if operation == 'retry':
            from omp_platform.jobs.supervision import check_budget
            check_budget(run, resource_limits(spec), store.native_check_usage(task=True)['wall_seconds'],
                         admission=True)
        call('set_workflow_phase', layer='solve')
        return call('solve_control', action=operation)['job']

    def execute(queued):
        code = BatchSubprocessRunner.run_worker(run, resource_limits(spec)['max_wall_seconds'] + 120)
        terminal = store.get_kv('solve_job')
        if (not terminal or terminal['job_id'] != queued['job_id'] or terminal['grant_id'] != queued['grant_id']
                or terminal['preview_sha256'] != queued['preview_sha256']):
            raise ValueError('study_queue_changed')
        recheck()
        if terminal['state'] == 'completed':
            return assess_point(store, worker_exit=code)
        return interrupted_completion(store, terminal) or _progress(store, terminal)

    return advance_job(store, job, grant, queue=queue, execute=execute, recheck=recheck, resume=may_resume)


def _progress(store, job):
    return dict(state=job['state'], run=str(store.run_dir), detail=job.get('detail'), selected=True,
                comparison_eligible=False, assessment=assess_run(store, scope='solve'))


def _run_result(control, definition, rows, selection):
    # A manual subset does not erase earlier attempts, including rejected probes.
    if load(control) != definition:
        raise ValueError('study_basis_changed')
    if selection is not None:
        from omp_platform.studies.adaptive import selection as current_selection
        if current_selection(control, definition) != selection:
            raise ValueError('adaptive_selection_changed')
    points = definition['points']
    rows = {name: rows[name] for name in points}
    stores = (RunStore(control.run_dir.parent / p['run_id']) for p in points.values())
    result = dict(status='ok' if points_completed(rows) else 'incomplete', points=rows,
                  usage=member_usage(stores), assessment=study_assessment(rows, definition=definition, selection=selection))
    if selection is not None:
        result['mesh_selection'] = selection
    return result


def command(args):
    if args.action in ('create','preview'):
        if not args.plan:
            raise ValueError('--plan required')
        plan = json.loads(args.plan.read_bytes())
        if args.action=='preview':
            from omp_platform.studies.study import prepare
            definition = prepare(args.path.resolve(strict=True),plan)
            reserved = sum(p['reserved_core_seconds'] for p in definition['points'].values())
            return dict(status='ok', definition_sha256=digest(definition), reserved_core_seconds=reserved, **definition)
        return create(args.path, plan)
    control = RunStore(args.path.resolve(strict=True))
    definition = load(control)
    if args.action in ('feedback', 'models', 'diagnose', 'plan-experiments', 'compare-sections', 'endurance'):
        if not args.plan:
            raise ValueError('--plan required')
        options = json.loads(args.plan.resolve(strict=True).read_bytes())
        if args.action == 'endurance':
            from omp_platform.jobs.endurance import audit
            return audit(control, definition, options)
        if args.action in ('plan-experiments', 'compare-sections'):
            from omp_platform.studies.counterfactuals import plan as propose, compare
            other = RunStore(args.compare_control.resolve(strict=True)) if args.compare_control else None
            operation = propose if args.action == 'plan-experiments' else compare
            return operation(control, definition, options, other)
        if args.action == 'diagnose':
            from omp_platform.post.credibility import diagnose
            return diagnose(control, definition, options)
        from omp_platform.studies.revisions import derive
        return derive(control, definition, args.action, options)
    if args.action=='report':
        from omp_platform.studies.study_report import report
        if getattr(args,'compare_control',None):
            if args.plot:
                raise ValueError('cross-control comparisons are read-only')
            from omp_platform.studies.revisions import compare_controls
            return compare_controls(control,RunStore(args.compare_control.resolve(strict=True)))
        if args.plot:
            admit_task(control.run_dir, operation='deliver')
        return report(control, definition, plot=args.plot, field_display=args.field_display)
    rows = {}
    state = None
    if args.action=='run' and definition['plan'].get('adaptive_mesh'):
        from omp_platform.studies.adaptive import selection
        if args.point:
            raise ValueError('adaptive run requires whole family')
        while True:
            state = selection(control, definition)
            if state['state'] != 'probe':
                break
            name = state['next']
            try:
                dispatch(control, definition['points'][name], 'probe', False)
            except (ValueError, RunStoreError) as exc:
                # Only a verified rollback consumes a candidate. Never retry a pending transaction.
                if selection(control, definition).get('next') == name:
                    raise
                print(json.dumps({name:dict(state='rejected', reason=str(exc))}), flush=True)
        if state['state']!='ready':
            rows = {n: dict(state='blocked' if n in state['selected'] else 'not_selected',
                            selected=n in state['selected'], comparison_eligible=False) for n in definition['points']}
            return _run_result(control, definition, rows, state)
        print(json.dumps({'mesh_selection':state}), flush=True)
        rows = {n:dict(state='not_selected', selected=False, comparison_eligible=False)
                for n in definition['points'] if n not in state['selected']}
    if args.point and args.point not in definition['points']:
        raise ValueError('unknown design point')
    for name, point in definition['points'].items():
        if name in rows:
            continue
        if args.point and args.point != name:
            if args.action == 'run':
                rows[name] = dict(state='not_selected', selected=False, comparison_eligible=False)
            continue
        try:
            rows[name] = dispatch(control, point, args.action, args.resume)
        except (OSError, ValueError, KeyError, RunStoreError, ProjectError, subprocess.TimeoutExpired) as exc:
            rows[name] = dict(state='blocked', reason=str(exc))
        if args.action=='run':
            print(json.dumps(wire_result({name:rows[name]}), ensure_ascii=True, allow_nan=False), flush=True)
    if not rows:
        raise ValueError('unknown design point')
    if args.action == 'run':
        return _run_result(control, definition, rows, state)
    complete = all(row['state'] in {'completed', 'pending', 'active'} for row in rows.values())
    return dict(status='ok' if complete else 'incomplete', points=rows)

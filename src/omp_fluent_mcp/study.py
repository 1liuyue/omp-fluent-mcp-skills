"""CLI orchestration over existing mesh Saga and isolated solve Worker."""
import json
import subprocess

from omp_platform.jobs import BatchSubprocessRunner
from omp_platform.project.manager import ProjectError
from omp_platform.store import RunStore, RunStoreError
from omp_platform.study import checked, create, load, materialize
from pyfluent_mcp_compat.server import OmpMcpServer


def dispatch(control, point, action, resume):
    store = materialize(control, point)
    run = store.run_dir
    spec = checked(store)
    job = store.get_kv('solve_job') or {}
    if store.has_unresolved_transactions() or (store.get_recovery_state() or {}).get('halted'):
        raise ValueError('unresolved_or_halted')
    if job.get('state') == 'completed':
        return dict(state='completed', run=str(run))
    mesh = 'mesh' in spec and 'parent_id' not in point
    actions = ['solve', 'qualify']
    if mesh:
        actions.append('mesh')
    if spec.get('figures'):
        actions.append('deliver')
    if any(s['monitor']['recovery'] for s in spec['solution']['stages']):
        actions.append('recover')
    server = OmpMcpServer(backend_mode='pyfluent', allowed_roots=[run.parent.parent])

    def call(name, **kw):
        result = server.call_tool(name, dict(run_dir=str(run), **kw))
        if result['status'] not in ('ok','preview','committed','pending-human'):
            raise ValueError(result.get('error') or result.get('error_code') or result['status'])
        return result

    grant = store.get_active_grant()
    if action == 'propose':
        if grant:
            return dict(state='active', run=str(run), actions=grant['allow_actions'])
        call('set_workflow_phase', layer='frame')
        proposal = call('grant_manage', action='propose', scope='write-approved', allow_actions=actions)
        return dict(state='pending', run=str(run), actions=actions, nonce=proposal['challenge_nonce'])
    if not grant or not set(actions).issubset(grant['allow_actions']):
        raise ValueError('independent_grant_required')
    if mesh and not job:
        rows = [r for r in store.list_transactions() if r['layer']=='mesh']
        if not rows:
            if action=='probe':
                from omp_platform.jobs.supervision import check_budget
                check_budget(run, spec['resource_limits'], 0, admission=True)
            call('set_workflow_phase', layer='mesh')
            patch = {'build_mesh':True}
            preview = call('cfd_transaction', patch=patch, dry_run=True)
            call('cfd_transaction', patch=patch, preview_sha256=preview['preview_sha256'], idempotency_key=point['key'])
        elif not any(r['status']=='committed' for r in rows):
            raise ValueError('previous_mesh_attempt_failed')
    if action == 'probe':
        return dict(state='meshed', run=str(run))
    call('set_workflow_phase', layer='solve')
    if not job:
        job = call('solve_control', action='submit')['job']
    elif resume and job['state']=='resumable':
        job = call('solve_control', action='resume')['job']
    elif resume and job['state']=='blocked' and not any(t['layer']=='solve' for t in store.list_transactions()):
        from omp_platform.jobs.supervision import check_budget
        check_budget(run, spec['resource_limits'], 0, admission=True)
        job = call('solve_control', action='retry')['job']
    if job['state']=='queued':
        BatchSubprocessRunner.run_worker(run, spec['resource_limits']['max_wall_seconds']+120)
        job = store.get_kv('solve_job')
    return dict(state=job['state'], run=str(run), detail=job.get('detail'))


def command(args):
    if args.action in ('create','preview'):
        if not args.plan:
            raise ValueError('--plan required')
        plan = json.loads(args.plan.read_bytes())
        if args.action=='preview':
            from omp_platform.study import prepare, digest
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
            from omp_platform.counterfactuals import plan as propose, compare
            other = RunStore(args.compare_control.resolve(strict=True)) if args.compare_control else None
            operation = propose if args.action == 'plan-experiments' else compare
            return operation(control, definition, options, other)
        if args.action == 'diagnose':
            from omp_platform.post.credibility import diagnose
            return diagnose(control, definition, options)
        from omp_platform.revisions import derive
        return derive(control, definition, args.action, options)
    if args.action=='report':
        from omp_platform.study_report import report
        if getattr(args,'compare_control',None):
            if args.plot:
                raise ValueError('cross-control comparisons are read-only')
            from omp_platform.revisions import compare_controls
            return compare_controls(control,RunStore(args.compare_control.resolve(strict=True)))
        return report(control, definition, plot=args.plot, field_display=args.field_display)
    rows = {}
    if args.action=='run' and definition['plan'].get('adaptive_mesh'):
        from omp_platform.adaptive import selection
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
            return dict(status='incomplete', mesh_selection=state)
        print(json.dumps({'mesh_selection':state}), flush=True)
        rows = {n:dict(state='not_selected') for n in definition['points'] if n not in state['selected']}
    for name, point in definition['points'].items():
        if name in rows:
            continue
        if args.point and args.point != name:
            continue
        try:
            rows[name] = dispatch(control, point, args.action, args.resume)
        except (OSError, ValueError, KeyError, RunStoreError, ProjectError, subprocess.TimeoutExpired) as exc:
            rows[name] = dict(state='blocked', reason=str(exc))
        if args.action=='run':
            print(json.dumps({name:rows[name]}, ensure_ascii=True), flush=True)
    if not rows:
        raise ValueError('unknown design point')
    accepted = {'completed','pending','active'} if args.action=='propose' else {'completed','not_selected'}
    return dict(status='ok' if all(row['state'] in accepted for row in rows.values()) else 'incomplete', points=rows)

"""Run a task-bound job or watch explicitly selected local project roots, serially."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from omp_platform.jobs import BatchSubprocessRunner
from omp_platform.jobs.supervision import check_budget, renewing, resource_limits, slot_requirements, workstation_slot
from omp_platform.post.assessment import assess_run
from omp_platform.post.outcomes import project_result, wire_result
from omp_platform.store import RunStore, RunStoreError, grant_allows
from omp_platform.store._coordination import same_process
from omp_platform.tx.permissions import needs_task_report, required_solve_actions
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.server import OmpMcpServer

from .advancement import AdvanceBusy, advancing


def _deliver(store, terminal, spec, call):
    """L5 cannot undo a commit. Keep reporting even if an image or evidence check failed."""
    from omp_platform.ir.figure_intent import obligations
    published = store.get_kv('artifact_group:figures') or {}
    planned = list(obligations(published.get('dependencies', {}).get('edition') or spec))
    delivery = terminal['delivery'] = dict(status='incomplete', planned_figures=planned, rendered_figures=[])
    if planned:
        try:
            # The controlled renderer stages the whole obligation set atomically.
            result = call('figure_render', figure_id=planned[0])
            if result.get('image_rendered') is not True:
                raise RunStoreError('image_not_rendered')
            delivery['rendered_figures'] = list(result.get('rendered_figures') or [planned[0]])
        except (RunStoreError, ValueError, OSError) as exc:
            terminal['delivery_error'] = str(exc)
    try:
        report = call('report_build')
        terminal['report'] = report['report_path']
        if 'memory_learning' in report:
            terminal['memory_learning'] = report['memory_learning']
    except (RunStoreError, ValueError, OSError) as exc:
        terminal.setdefault('delivery_error', str(exc))
        delivery['report_error'] = str(exc)
    current = assess_run(store, scope='solve', depth='full')
    if current['delivery']['state'] != 'complete':
        errors = current['delivery']['reason_codes']
        terminal.setdefault('delivery_error', errors[0] if errors else 'incomplete_delivery')
    if 'delivery_error' not in terminal:
        delivery['status'] = 'complete'
    for gate in ('environment', 'inputs', 'solve_integrity', 'delivery'):
        if gate == 'delivery' and 'delivery_error' in terminal:
            continue
        try:
            call('approve_gate', gate_id=gate, verdict=MECHANICAL_MAX_VERDICT.value,
                 reason=f'{gate}: checked against current frozen evidence')
        except RunStoreError as exc:
            terminal.setdefault('evidence_error', str(exc))


def _attempt(store, terminal, status):
    reasons = []
    for error in (terminal.get('delivery_error'), terminal.get('delivery', {}).get('report_error')):
        if error and error not in reasons:
            reasons.append(error if error.isidentifier() else 'delivery_failed')
    store.append_event(phase='deliver', action='delivery_attempt', target=terminal['job_id'], mutating=True,
                       status=status, detail=dict(tx_id=terminal['detail'], reason_codes=reasons,
                                                  rendered=terminal.get('delivery', {}).get('rendered_figures', []),
                                                  report_registered='report' in terminal))


def process_job(run_dir: Path, *, disk_reference=None, disk_preflight=None) -> dict:
    store = RunStore(run_dir)
    frozen = store.verify_spec_snapshot_integrity()
    with workstation_slot(**slot_requirements(frozen.get('spec') or {})) as slot:
        job = store.get_kv('solve_job')
        if not job or job['state'] != 'queued':
            raise RunStoreError('No queued solve; never replay a started job')
        disk_plan = None
        if disk_preflight is not None or disk_reference is not None:
            if disk_reference is None or disk_preflight is None:
                raise ValueError("missing_storage_reference_or_preflight")
            from omp_platform.project.disk_plan import recheck_disk
            disk_plan = recheck_disk(run_dir, disk_reference, disk_preflight)
            if not disk_plan["fits_frequent"]:
                return project_result('solve run', dict(state="blocked", reason="insufficient_estimated_disk_space",
                                                        disk_plan=disk_plan), store=store, scope='solve')
        worker = 'worker-' + secrets.token_hex(12)
        server = OmpMcpServer(session_id=worker, backend_mode='pyfluent', allowed_roots=[store.run_dir.parent.parent])
        server.worker_id = worker
        server.worker_slot = slot
        job_id = job['job_id']
        store.transition_solve_job(job_id, 'claim', worker=worker)
        outcome, detail = 'blocked', 'worker_interrupted'
        meter = None

        def call(name, **kwargs):
            try:
                result = server.call_tool(name, {'run_dir': str(store.run_dir), **kwargs})
            except OSError as exc:
                raise RunStoreError(type(exc).__name__) from exc
            if result['status'] not in ('ok', 'preview', 'committed', 'rendered'):
                raise RunStoreError(result.get('error_code') or result.get('error') or result.get('reason')
                                    or result.get('message') or result['status'])
            return result

        recommendations = {}

        def enter(layer):
            result = call('set_workflow_phase', layer=layer)
            recommendations[layer] = result['memory']

        raw_stall = os.environ.get('OMP_FLUENT_STALL_TIMEOUT_S', '').strip()
        stall_s = float(raw_stall) if raw_stall else 600.0
        with renewing(store, worker, stall_timeout_s=stall_s) as lease:
            server.progress_lease = lease
            def _ping():
                if lease is not None:
                    lease.mark_progress()
            try:
                enter('solve')
                _ping()
                request = {'solve_spec': True}
                preview = call('cfd_transaction', dry_run=True, patch=request)
                if preview['preview_sha256'] != job['preview_sha256']:
                    raise RunStoreError('stale_job_preview')
                integrity = store.verify_spec_snapshot_integrity()
                if not integrity['ok'] or not integrity.get('anchored') or not integrity.get('spec'):
                    raise RunStoreError('invalid_worker_spec')
                spec = integrity['spec']
                grant = store.get_active_grant()
                if not grant_allows(grant, required_solve_actions(spec, delivery=True), grant_id=job['grant_id']):
                    raise RunStoreError('permission_denied')
                check_budget(
                    run_dir,
                    resource_limits(spec),
                    store.native_check_usage(task=True)['wall_seconds'],
                    admission=True,
                    cell_count=(spec.get('source') or {}).get('cell_count'),
                )
                limits = resource_limits(spec)
                cores = max(1, int(limits.get('max_cores', 1)))
                operation = 'resume' if job.get('resume_tx') else 'retry' if job.get('generation') else 'solve'
                remaining = limits['max_wall_seconds'] - store.native_check_usage(task=True)['wall_seconds']
                meter = store.reserve_execution(operation, cores, remaining, flexible=True).start()
                server.execution_meter = meter
                store.verify_execution_owner(worker, running=True)
                call('connect', cores=cores, mode='solver')
                meter.check()
                _ping()
                result = call('cfd_transaction', patch=request, idempotency_key=job_id, preview_sha256=job['preview_sha256'])
                _ping()
                outcome, detail = 'completed', result['tx_id']
            except RunStoreError as exc:
                detail = str(exc)
            finally:
                clean = not server.backend.connected or server.call_tool('disconnect').get('exited') is True
                if store.has_unresolved_transactions():
                    outcome = 'unknown-interrupted'
                if meter is not None:
                    clean = clean and not meter.external_pending
                    try:
                        meter.finish(outcome, verified_end=clean)
                    except RunStoreError as exc:
                        # Bad timing is durably recorded by finish(). It cannot undo a committed solve.
                        if str(exc) != 'invalid_resource_clock':
                            raise
                    server.execution_meter = None
                terminal = store.transition_solve_job(job_id, outcome, worker=worker, detail=detail)
                error = store.solve_cleanup_error(terminal)
                if isinstance(error, str) and error:
                    terminal['cleanup_error'] = error
        if outcome == 'completed':
            try:
                enter('post')
                if 'deliver' in grant['allow_actions'] and needs_task_report(spec):
                    if not grant_allows(store.get_active_grant(), grant_id=job['grant_id']):
                        raise RunStoreError('delivery_grant_changed')
                    _attempt(store, terminal, 'started')
                    enter('deliver')
                    _deliver(store, terminal, spec, call)
            except (RunStoreError, OSError, ValueError) as exc:
                terminal['delivery_error'] = str(exc) if isinstance(exc, RunStoreError) else type(exc).__name__
            if needs_task_report(spec) and not store.has_unresolved_transactions():
                _attempt(store, terminal, 'failed' if 'delivery_error' in terminal else 'complete')
        if disk_plan is not None:
            terminal['disk_plan'] = disk_plan
        terminal['memory'] = recommendations
        if outcome != 'completed':
            return project_result('solve run', terminal, assessment=dict(
                assessment_version=1, scope='solve', purpose='operation', verification_depth='summary',
                execution=dict(state=outcome, job_id=job_id, job_state=outcome)))
        return project_result('solve run', terminal, store=store, scope='solve', depth='full')


def dispatch(root: Path) -> int:
    """One bounded pass. Never import or run code from an inspected project."""
    failed = 0
    root = root.resolve(strict=True)
    for db in sorted(root.rglob('.evidence/state.db')):
        run = db.parents[1]
        if run.parent.name != 'runs' or not db.resolve().is_relative_to(root):
            continue
        store = RunStore(run)
        job = store.get_kv('solve_job')
        if not job:
            continue
        if job['state'] == 'queued':
            try:
                with advancing(run):
                    # Discovery predates the launch lock. Never dispatch a different queue or claimed Job.
                    if store.get_kv('solve_job') != job:
                        continue
                    anchor = store.verify_spec_snapshot_integrity()
                    if (not grant_allows(store.get_active_grant(), grant_id=job['grant_id'])
                            or not anchor['ok']
                            or store.has_unresolved_transactions() or (store.get_recovery_state() or {}).get('halted')):
                        failed += 1
                        continue
                    limits = resource_limits(anchor.get('spec') or {})
                    store.require_task_not_stopped(anchor)
                    store.check_execution_start()
                    failed += int(BatchSubprocessRunner.run_worker(run, limits.get('max_wall_seconds', 86400) + 120) != 0)
            except AdvanceBusy:
                continue
            except (RunStoreError, OSError, subprocess.TimeoutExpired):
                failed += 1
            job = store.get_kv('solve_job')
        if job.get('worker') and job['state'] in ('running', 'paused', 'interrupting'):
            try:
                if job['lease_until'] > time.time() and same_process(job):
                    continue
                print(store.transition_solve_job(job['job_id'], 'reconcile'), flush=True)
            except RunStoreError as exc:
                print(str(exc), file=sys.stderr)
            failed += 1
    return failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('run_dir', type=Path, help='Run, or trusted root for --watch/--drain')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--watch', action='store_true', help='Continuously discover queued runs')
    mode.add_argument('--drain', action='store_true', help='Process one queue snapshot and exit')
    args = parser.parse_args()
    try:
        if args.watch or args.drain:
            while True:
                failed = dispatch(args.run_dir)
                if args.drain:
                    return int(bool(failed))
                time.sleep(3)
        result = process_job(args.run_dir)
    except (RunStoreError, ValueError, OSError) as exc:
        result = project_result('solve run', dict(state='blocked', reason=str(exc)))
        print(json.dumps(wire_result(result), allow_nan=False))
        return 2
    print(json.dumps(wire_result(result), allow_nan=False))
    return 0 if result['command_outcome']['met'] else 2


if __name__ == '__main__':
    raise SystemExit(main())

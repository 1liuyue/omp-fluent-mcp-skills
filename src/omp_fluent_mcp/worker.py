"""Run an approved job or watch explicitly selected local project roots, serially."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

import psutil

from omp_platform.jobs import BatchSubprocessRunner
from omp_platform.jobs.supervision import check_budget, renewing, workstation_slot
from omp_platform.store import RunStore, RunStoreError
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from pyfluent_mcp_compat.server import OmpMcpServer


def process_job(run_dir: Path, *, disk_reference=None, disk_preflight=None) -> dict:
    with workstation_slot():
        store = RunStore(run_dir)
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
                return dict(state="blocked", reason="insufficient_estimated_disk_space", disk_plan=disk_plan)
        worker = 'worker-' + secrets.token_hex(12)
        server = OmpMcpServer(session_id=worker, backend_mode='pyfluent', allowed_roots=[store.run_dir.parent.parent])
        server.worker_id = worker
        job_id = job['job_id']
        store.transition_solve_job(job_id, 'claim', worker=worker)
        outcome, detail = 'blocked', 'worker_interrupted'

        def call(name, **kwargs):
            result = server.call_tool(name, {'run_dir': str(store.run_dir), **kwargs})
            if result['status'] not in ('ok', 'preview', 'committed', 'rendered'):
                raise RunStoreError(result.get('error') or result.get('message') or result.get('error_code', result['status']))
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
                from omp_platform.tx.permissions import required_solve_actions
                integrity = store.verify_spec_snapshot_integrity()
                if not integrity['ok'] or not integrity.get('anchored') or not integrity.get('spec'):
                    raise RunStoreError('invalid_worker_spec')
                spec = integrity['spec']
                grant = store.get_active_grant()
                if (not grant or grant['grant_id'] != job['grant_id'] or grant['scope'] == 'read-only'
                        or not set(required_solve_actions(spec, delivery=True)).issubset(grant['allow_actions'])
                        or ('udf' in spec and grant.get('approval_method') not in {'oob-tty', 'oob-hmac-token'})):
                    raise RunStoreError('permission_denied')
                check_budget(
                    run_dir,
                    spec['resource_limits'],
                    0,
                    admission=True,
                    cell_count=(spec.get('source') or {}).get('cell_count'),
                )
                cores = max(1, int(spec.get('resource_limits', {}).get('max_cores', 1)))
                call('connect', cores=cores, mode='solver')
                _ping()
                result = call('cfd_transaction', patch=request, idempotency_key=job_id, preview_sha256=job['preview_sha256'])
                _ping()
                outcome, detail = 'completed', result['tx_id']
            except RunStoreError as exc:
                detail = str(exc)
            finally:
                if server.backend.connected and server.call_tool('disconnect').get('exited') is not True:
                    outcome, detail = 'unknown-interrupted', 'session_exit_not_verified'
                if store.has_unresolved_transactions():
                    outcome = 'unknown-interrupted'
                terminal = store.transition_solve_job(job_id, outcome, worker=worker, detail=detail)
        if outcome == 'completed':
            enter('post')
        grant = store.get_active_grant()
        if (outcome == 'completed' and grant and grant['grant_id']==job['grant_id'] and 'deliver' in grant['allow_actions']
                and (spec.get('figures') or any(stage.get('monitor') for stage in spec['solution']['stages']))):
            enter('deliver')
            for template in spec.get('figures', []):
                result = call('figure_render', figure_id=template, template=template)
                if not result.get('image_rendered'):
                    raise RunStoreError('image_not_rendered')
            for gate in ('environment','inputs','delivery'):
                result = server.call_tool('approve_gate', {'run_dir':str(store.run_dir), 'gate_id':gate,
                    'verdict':MECHANICAL_MAX_VERDICT.value,'reason':'Frozen inputs, host and solve evidence rechecked'})
                if result['status'] != 'ok':
                    terminal['delivery_error'] = result['error_code']
                    break
            report = call('report_build')
            terminal['report'] = report['report_path']
            if 'memory_learning' in report:
                terminal['memory_learning'] = report['memory_learning']
        if disk_plan is not None:
            terminal['disk_plan'] = disk_plan
        return {**terminal, 'memory': recommendations}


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
            limits = (store.verify_spec_snapshot_integrity().get('spec') or {}).get('resource_limits', {})
            try:
                failed += int(BatchSubprocessRunner.run_worker(run, limits.get('max_wall_seconds', 86400) + 120) != 0)
            except subprocess.TimeoutExpired:
                failed += 1
            job = store.get_kv('solve_job')
        if job.get('worker') and job['state'] in ('running', 'paused', 'interrupting'):
            if job['lease_until'] <= time.time() or not psutil.pid_exists(job['pid']):
                try:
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
        print(json.dumps({'state': 'blocked', 'reason': str(exc)}))
        return 2
    print(json.dumps(result))
    return int(result['state'] != 'completed' or 'delivery_error' in result)


if __name__ == '__main__':
    raise SystemExit(main())

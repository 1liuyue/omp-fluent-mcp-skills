"""Run two independently approved, stationary VOF diagnostics with a barrier before each stage."""
from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import contextlib
from copy import deepcopy
import json
import multiprocessing
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))

from omp_platform.jobs.supervision import host_budget_advisory, workstation_slot
from omp_platform.store import RunStore
from omp_platform.tx.vof_probe import operations, sst_seed, verified_preparation
from pyfluent_mcp_compat.server import OmpMcpServer
from pyfluent_mcp_compat.vof_native import verified_spec

STAGES = ('initialize_vof', 'prepare_vof', 'probe_vof_batch')
MODES = ('zero', 'hydrostatic')


def validate_pair(specs):
    stripped = []
    for mode in MODES:
        spec = deepcopy(specs[mode])
        operations(spec, 'probe_vof_batch')
        sst_seed(spec)
        if (spec['resource_limits']['max_cores'] != 2 or not spec['vof'].get('instability_guard')
                or spec['vof']['static_initialization'].pop('pressure_mode') != mode):
            raise ValueError('expected guarded, stationary two-core Runs in zero, hydrostatic order')
        stripped.append(spec)
    if stripped[0] != stripped[1]:
        raise ValueError('paired specs must differ only in initial pressure')


def authorized(store):
    grant = store.get_active_grant()
    return bool(grant and grant['approval_method'] in {'oob-tty', 'oob-hmac-token'}
                and grant['scope'] in {'write-approved', 'full-delegation'}
                and {'solve', 'qualify'} <= set(grant['allow_actions']))


def inspect_pair(runs):
    if len({path.parent.parent for path in runs.values()}) != 2:
        raise ValueError('independent registered project roots required')
    frozen = {mode: verified_spec(path) for mode, path in runs.items()}
    validate_pair({mode: value['spec'] for mode, value in frozen.items()})
    checks = {}
    for mode, path in runs.items():
        store = RunStore(path)
        spec = frozen[mode]['spec']
        resources = host_budget_advisory(path, spec['resource_limits'], cell_count=spec['source']['cell_count'])
        checks[mode] = dict(approved=authorized(store), transactions=len(store.list_transactions()),
                            spec_sha256=frozen[mode]['spec_sha256'], cores=2,
                            iterations=spec['solution']['stages'][0]['monitor']['batch_iterations'],
                            budget=resources)
    return checks


def blockers(checks):
    reasons = []
    if not all(x['approved'] for x in checks.values()):
        reasons.append('independent_grant_required')
    if any(x['transactions'] for x in checks.values()):
        reasons.append('nonempty_run_requires_review')
    budgets = [x['budget'] for x in checks.values()]
    if (not all(b['would_pass_admission'] for b in budgets)
            or min(b['effective_available_ram_gb'] for b in budgets)
            < sum(b['admission_floor_gb'] for b in budgets)):
        reasons.append('paired_host_budget')
    return reasons


def _bind_barrier(barrier):
    global _barrier
    _barrier = barrier


def _transaction(path, expected, stage, barrier):
    """Synchronize the previews, then submit two independent transactions."""
    store = RunStore(path)
    if (not authorized(store) or verified_spec(path)['spec_sha256'] != expected['spec_sha256']
            or len(store.list_transactions()) != STAGES.index(stage)):
        raise ValueError('changed_pair')
    server = OmpMcpServer(backend_mode='pyfluent', work_dir=path, allowed_roots=[path.parent.parent])

    def call(tool, **args):
        return server.call_tool(tool, dict(run_dir=str(path), **args))

    if call('set_workflow_phase', layer='solve')['status'] != 'ok':
        raise RuntimeError('phase')
    patch = {stage: True}
    try:
        active = call('connect', dimension=3, cores=2, mode='solver')
        if (active.get('status') != 'ok' or active.get('cores') != 2 or active.get('processor_count') != 2
                or active.get('connected') is not True or active.get('reused')):
            raise RuntimeError('connect')
        preview = call('cfd_transaction', patch=patch, dry_run=True)
        if preview.get('status') != 'preview' or preview['context']['session']['cores'] != 2:
            raise RuntimeError('preview')
        barrier.wait(timeout=900)
        digest = preview['preview_sha256']
        started = time.time()
        tx = call('cfd_transaction', dry_run=False, patch=patch,
                  preview_sha256=digest, idempotency_key=f'{stage}-{digest}')
        if tx.get('status') != 'committed' or tx.get('duplicate') is not False:
            return dict(status='blocked', stage=stage, transaction_status=tx.get('status'),
                        tx_id=tx.get('tx_id'), error_code=tx.get('error_code'))
        evidence = tx['readback']
        if evidence.get('qualified') is not False:
            raise ValueError('unexpected_qualification')
        if stage == 'initialize_vof' and evidence.get('zero_steps_verified') is not True:
            raise ValueError('initial_zero_steps_unconfirmed')
        if stage == 'prepare_vof' and not verified_preparation(evidence, verified_spec(path)['spec']):
            raise ValueError('preparation_unverified')
        progress = evidence.get('progress', {})
        return dict(status='committed', stage=stage, tx_id=tx['tx_id'], cores=active['processor_count'],
                    transaction_start_epoch_s=started, transaction_end_epoch_s=time.time(),
                    iterations=0 if stage == 'initialize_vof' else evidence['iterations'],
                    stop=progress.get('stop'), samples=progress.get('samples', []))
    finally:
        if server.backend.connected and server.call_tool('disconnect').get('exited') is not True:
            raise RuntimeError('session_exit')


def _worker(path, checks, stage):
    try:
        with workstation_slot(max_slots=2, reserve_cores=2, reserve_ram_gb=checks['budget']['admission_floor_gb']):
            _barrier.wait(timeout=120)
            with open(os.devnull, 'w') as sink, contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
                return _transaction(path, checks, stage, _barrier)
    except Exception as exc:
        _barrier.abort()
        return dict(status='blocked', stage=stage, error_type=type(exc).__name__)


def run_stage(runs, checks, stage):
    ctx = multiprocessing.get_context('spawn')
    with ProcessPoolExecutor(2, mp_context=ctx, initializer=_bind_barrier, initargs=(ctx.Barrier(2),)) as pool:
        futures = {mode: pool.submit(_worker, path, checks[mode], stage) for mode, path in runs.items()}
        return {mode: f.result() for mode, f in futures.items()}


def run_pair(runs, execute=False):
    checks = inspect_pair(runs)
    reasons = blockers(checks)
    result = dict(status='blocked' if reasons else 'ready', checks=checks, blockers=reasons, stages=[],
                  qualified=False)
    if not execute or reasons:
        return result
    for stage in STAGES:
        pair = run_stage(runs, checks, stage)
        result['stages'].append(pair)
        if set(pair) != set(MODES) or any(v.get('status') != 'committed' for v in pair.values()):
            result.update(status='blocked', blockers=[stage])
            return result
    result['status'] = 'diagnostic_complete'
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for mode in MODES:
        parser.add_argument(mode, type=Path)
    parser.add_argument('--execute', action='store_true', help='Run one guarded batch on each fresh, approved Run')
    args = parser.parse_args()
    runs = {mode: getattr(args, mode).resolve(strict=True) for mode in MODES}
    result = run_pair(runs, args.execute)
    print(json.dumps(result, indent=2, allow_nan=False))
    return 2 if result['status'] == 'blocked' else 0


if __name__ == '__main__':
    raise SystemExit(main())

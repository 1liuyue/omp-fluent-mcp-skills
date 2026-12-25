"""Qualify measured continuous work, not the elapsed age of a run directory or lease."""
import json
import math

from pydantic import Field

from ..post.solve_evidence import verified_solution
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..studies.study import checked, digest, validate_binding
from ..tx.segments import checked_checkpoint
from ..tx.simulation_spec import _Strict


class Endurance(_Strict):
    point: str
    min_cells: int = Field(gt=0)
    min_iterations: int = Field(gt=0)
    min_active_seconds: float = Field(gt=0)
    min_segments: int = Field(ge=2)


def summarize(parts, limits, cfg, cells, final):
    if not parts:
        raise ValueError('missing_segment_telemetry')
    active = checkpoint = 0.
    segments = samples = iterations = size = 0
    last = None
    for part in parts:
        rows = part['batches']
        segments += bool(rows)
        duration = part['checkpoint_elapsed_s']
        if not 0<=duration<math.inf or part['pair_bytes']<=0:
            raise ValueError('invalid_checkpoint_telemetry')
        checkpoint += duration
        size += part['pair_bytes']
        for row in rows:
            start = row['initial_iteration']
            if ((last is not None and last!=start) or row['completed']<=0 or
                    row['last']['iter']!=start+row['completed'] or not 0<row['batch_elapsed_s']<math.inf):
                raise ValueError('invalid_batch_progress')
            last = row['last']['iter']
            active += row['batch_elapsed_s']
            samples += 1
            iterations += row['completed']
    elapsed = final['elapsed_s']
    if not 0<active<=elapsed<math.inf or active+checkpoint>elapsed+1.e-3:
        raise ValueError('invalid_elapsed_telemetry')
    peak = final['peak_sampled_rss_bytes']
    free = final['min_free_disk_bytes']
    checks = dict(cells=cells>=cfg.min_cells, iterations=iterations>=cfg.min_iterations,
                  active=active>=cfg.min_active_seconds, segments=segments>=cfg.min_segments,
                  ram=0<peak<=limits['max_ram_gb']*1e9, disk=free>=limits['min_free_disk_gb']*1e9,
                  time=elapsed<=limits['max_wall_seconds'])
    return dict(status='ok' if all(checks.values()) else 'incomplete', checks=checks, cells=cells,
                iterations=iterations, active_batch_seconds=active, elapsed_s=elapsed, samples=samples,
                iteration_segments=segments, checkpoint_count=len(parts), checkpoint_bytes=size,
                checkpoint_elapsed_s=checkpoint, peak_sampled_rss_bytes=peak, min_free_disk_bytes=free,
                basis='single worker generation; iteration RPC and sampling only, excluding setup, checkpoints and idle intervals',
                physical_qualified=False)


def audit(control, definition, options):
    cfg = Endurance.model_validate(options)
    point = definition['points'][cfg.point]
    store = RunStore(control.run_dir.parent/point['run_id'])
    spec = checked(store)
    _, bound = validate_binding(store, spec['study_point'])
    job = store.get_kv('solve_job') or {}
    if (definition!=bound or job.get('state')!='completed' or job.get('generation')!=1 or
            (store.get_recovery_state() or {}).get('halted')):
        raise ValueError('one_uninterrupted_completed_worker_required')
    receipt, source = verified_solution(store,verify_fields=True)
    txs = store.list_transactions()
    last = next(t for t in txs if t['tx_id']==source['tx_id'])
    if any(t['status']!='committed' for t in txs if t['layer']=='solve'):
        raise ValueError('interrupted_solve')
    parts = []
    for tx in txs:
        if tx['layer']!='solve' or not tx['idempotency_key'].startswith(last['idempotency_key']+':part:'):
            continue
        part = json.loads(tx['readback_json'])
        checked_checkpoint(store.run_dir,part)
        if part['segment']!=len(parts):
            raise ValueError('non_contiguous_segments')
        for row in part['batches']:
            path = resolve_confined_path(store.run_dir/row['transcript'], [store.run_dir], must_exist=True)
            if sha256_file(path)!=row['sha256'] or row.get('resamples') or row.get('window_reset'):
                raise ValueError('interrupted_or_unverified_batch')
        parts.append(part)
    stats = summarize(parts, spec['resource_limits'], cfg, receipt['pair']['cell_count'], json.loads(last['readback_json']))
    return dict(stats, run_id=store.run_dir.name, source=source, plan_sha256=digest(options), thresholds=options,
                stops=[s['stop'] for s in receipt['stages']])

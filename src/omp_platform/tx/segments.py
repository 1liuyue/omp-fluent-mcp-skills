"""Bounded solver transactions within a frozen Worker plan. No pending parent Saga."""
import json
import re
from pathlib import Path
import shutil
import time

import h5py

from ..security import resolve_confined_path
from ..store import RunStoreError, sha256_file


def transaction_request(preview: dict) -> dict:
    """Bind both ordinary and final segmented solves to the exact preview."""
    return {key: preview[key] for key in ('patch', 'compiled_ops', 'boundary_areas', 'expected_readback',
                                          'context', 'backend', 'snapshot_sha256')}


def checked_checkpoint(root: Path, record: dict) -> str:
    ref = record['resume_ref']
    name = ref.removeprefix('pyfluent-ckpt-')
    if not ref.startswith('pyfluent-ckpt-') or not name.replace('-', '').isalnum():
        raise ValueError('invalid_checkpoint_reference')
    directory = root / 'solve/checkpoints'
    sidecar = resolve_confined_path(directory / (name+'.ckpt.json'), [root], must_exist=True)
    if sha256_file(sidecar) != record['metadata_sha256']:
        raise ValueError('checkpoint_metadata_changed')
    meta = json.loads(sidecar.read_bytes())
    if meta['checkpoint_ref'] != ref:
        raise ValueError('checkpoint_ref_mismatch')
    for kind in ('cas', 'dat'):
        filename = f'{name}.{kind}.h5'
        path = resolve_confined_path(directory / filename, [root], must_exist=True)
        if meta[kind+'_name'] != filename or sha256_file(path) != meta[kind+'_sha256']:
            raise ValueError('checkpoint_pair_changed')
    if record.get('last_iteration') is not None:
        with h5py.File(path, 'r') as data:
            raw = data['settings/Data Variables'][0]
            # After restart Fluent retains older solution points. Bind the count to this file, not position.
            entries = re.findall(rb'\((\d+) \(unsteady\? \. #f\).*?\(data-file \. "([^"]+)"\)', raw)
            steps = [int(n) for n, filename in entries if filename.replace(b'\\', b'/').split(b'/')[-1] == path.name.encode()]
            if steps != [record['last_iteration']] or data['settings/Case File'][0] != meta['cas_name'].encode():
                raise ValueError('checkpoint_iteration_mismatch')
    return ref


class SegmentJournal:
    def __init__(self, guard, backend, preview, key):
        self.guard, self.backend = guard, backend
        self.store = guard.store
        self.key, self.digest = key, preview['preview_sha256']
        self.number = 0
        self.tx_id = self.before = None
        self.resume = None
        self.preview = preview
        self.pair_bytes = 0
        job = self.store.get_kv('solve_job')
        if job.get('resume_tx'):
            transactions = self.store.list_transactions()
            tx = next(t for t in reversed(transactions) if t['status'] == 'committed')
            state = json.loads(tx['readback_json'])
            if (tx['status'] != 'committed' or tx['tx_id'] != job['resume_tx'] or
                    tx['preview_sha256'] != self.digest or not state['restartable'] or
                    tx['idempotency_key'] != f"{key}:part:{state['segment']}"):
                raise RunStoreError('invalid_resume_transaction')
            checked_checkpoint(self.store.run_dir, state)
            self.pair_bytes = state.get('pair_bytes', 0)
            self.number = sum(t['idempotency_key'].startswith(key + ':part:') for t in transactions)
            history = []
            for prior in transactions:
                if not prior['idempotency_key'].startswith(key + ':part:'):
                    continue
                if prior['status'] == 'rolled_back' and not prior['resolution']:
                    continue
                part = json.loads(prior['readback_json'])
                if prior['status'] != 'committed' or prior['preview_sha256'] != self.digest:
                    raise RunStoreError('broken_segment_chain')
                if part['stage'] == state['stage']:
                    for row in part['batches']:
                        if row['batch'] != len(history)+1 or row['tx_id'] != prior['tx_id']:
                            raise RunStoreError('broken_batch_chain')
                        history.append(row)
            if history and history[-1]['last']['iter'] != state['last_iteration']:
                raise RunStoreError('resume_position_mismatch')
            self.resume = dict(state, batches=history)
            guard.started -= max(state['elapsed_s'], job.get('elapsed_s', 0))
            guard.peak_rss = state['peak_sampled_rss_bytes']
            guard.min_free = state['min_free_disk_bytes']

    def begin(self, operation, *, final=False):
        self.guard()
        if self.tx_id:
            raise RunStoreError('previous_segment_pending')
        reserve = self.guard.limits.get('min_free_disk_gb',0) * 1e9
        if shutil.disk_usage(self.store.run_dir).free < reserve + self.pair_bytes:
            raise RunStoreError('insufficient_checkpoint_space')
        request = {'segment': self.number, 'operation': operation, 'checkpoint': self.before}
        if final:
            request = transaction_request(self.preview)
        row, existed = self.store.begin_transaction(
            idempotency_key=self.key if final else f'{self.key}:part:{self.number}', layer='solve',
            preview_sha256=self.digest, request=request, worker=self.guard.worker)
        if existed:
            raise RunStoreError('segment_replay_forbidden')
        self.tx_id = self.guard.tx_id = row['tx_id']
        self.guard()
        if not self.before:
            self.before = self.backend.source_checkpoint(self.tx_id)
        if not self.before:
            raise ValueError('no_segment_checkpoint')

    def commit(self, state, *, restartable=True, objective_history=None, verify_end=None):
        self.guard()
        if self.backend.readback(['solution_available'])['solution_available'] is not True:
            raise ValueError('segment_solution_unavailable')
        started = time.monotonic()
        label = self.tx_id + '-end'
        ref = self.backend.checkpoint(label)
        metadata = self.store.run_dir / 'solve/checkpoints' / (label + '.ckpt.json')
        self.pair_bytes = sum((metadata.parent / f'{label}.{kind}.h5').stat().st_size for kind in ('cas','dat'))
        record = dict(state, segment=self.number, resume_ref=ref, metadata_sha256=sha256_file(metadata),
                      pair_bytes=self.pair_bytes, restartable=restartable, **self.guard.resources())
        checked_checkpoint(self.store.run_dir, record)
        if objective_history is not None:
            from ..post.study_metrics import gate_checkpoint
            spec = self.store.verify_spec_snapshot_integrity()['spec']
            gate_checkpoint(self.store.run_dir, label, spec, objective_history)
        if verify_end:
            verify_end()
        self.guard()
        record.update(checkpoint_elapsed_s=time.monotonic()-started, **self.guard.resources())
        self.store.finalize_transaction(tx_id=self.tx_id, status='committed', checkpoint_ref=self.before, readback=record)
        self.tx_id = None
        self.before = ref
        self.number += 1

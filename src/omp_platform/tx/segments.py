"""Bounded solver transactions within a frozen Worker plan. No pending parent Saga."""
from hashlib import sha256
import json
import re
from pathlib import Path
import shutil
import time

import h5py

from ..security.paths import file_stamp, resolve_confined_path
from ..store import RunStore, RunStoreError, sha256_file
from .spec_compiler import _unique_fields


CLEANUP_KEY = 'task_checkpoint_cleanup:'
CHECKPOINT_SUFFIXES = ('.cas.h5', '.dat.h5', '.ckpt.json')


def checkpoint_pin(root, rel):
    path = resolve_confined_path(root / rel, [root], must_exist=True)
    if path != root / rel:
        raise ValueError(f'Non-canonical checkpoint path: {rel}')
    dev, ino, size, mtime, changed = file_stamp(path, exclusive=True)
    return dev, ino, mtime, changed, size


def _checkpoint_pins(root, label):
    return {rel: checkpoint_pin(root, rel)
            for rel in (f'solve/checkpoints/{label}{suffix}' for suffix in CHECKPOINT_SUFFIXES)}


def require_checkpoint_pins(root, pins):
    for rel, expected in pins.items():
        if checkpoint_pin(root, rel) != expected:
            raise ValueError('checkpoint_changed_before_commit')


def require_retained_checkpoint(conn, ref):
    """An intent is already an exclusive retirement, not evidence of deletion."""
    if isinstance(ref, str) and ref.lower().startswith('pyfluent-ckpt-') and conn.execute(
            "SELECT 1 FROM run_kv WHERE key=? UNION ALL SELECT 1 FROM events "
            "WHERE phase='deliver' AND action='checkpoint_retirement' AND target=? LIMIT 1",
            (CLEANUP_KEY + ref.lower(), ref.lower())).fetchone():
        raise RunStoreError('checkpoint_retired')


def require_retained_file(conn, rel):
    path = Path(rel)
    if path.parent == Path('solve/checkpoints'):
        for suffix in CHECKPOINT_SUFFIXES:
            if path.name.lower().endswith(suffix):
                require_retained_checkpoint(conn, 'pyfluent-ckpt-' + path.name[:-len(suffix)])


def segment_records(store, job, transactions):
    """Verify ledger-only chain, including the worker of *each* generation.

    Physical files are required only for a point actually consumed. A retired
    intermediate still contributes its batch and transaction receipts.
    """
    key = job['job_id'] + ':part:'
    snapshot = store.get_kv('spec_snapshot_sha256')
    lineage = store.get_kv('task_lineage')
    if not snapshot or not lineage or lineage['snapshot_sha256'] != snapshot or job['task_id'] != lineage['task_id']:
        raise ValueError('checkpoint_identity_unverified')
    previous = None
    generation = 0
    records = {}
    for number, tx in enumerate(t for t in transactions if t['idempotency_key'].startswith(key)):
        request = json.loads(tx['request_json'], object_pairs_hook=_unique_fields)
        tx_id = tx['tx_id']
        owner = store.get_kv('task_tx:' + tx_id)
        if (tx['layer'] != 'solve' or tx['idempotency_key'] != key + str(number)
                or type(request['segment']) is not int or request['segment'] != number
                or tx['preview_sha256'] != job['preview_sha256']
                or request.get('snapshot_sha256', snapshot) != snapshot
                or not owner or not owner.get('worker') or owner != store.get_kv('task_owner:' + owner['worker'])
                or any(owner[k] != job[k] for k in ('job_id', 'grant_id', 'task_id', 'instruction_id', 'preview_sha256'))
                or type(owner['generation']) is not int or not 0 < owner['generation'] <= job['generation']
                or owner['generation'] < generation
                or owner['generation'] == job['generation'] and job['state'] != 'resumable'
                and owner['worker'] != job.get('worker')):
            raise ValueError('segment_owner_mismatch')
        restore = request['operation'] == 'restore'
        if previous and (restore != (owner['generation'] > generation)
                         or restore and request.get('resume_ref', previous) != previous
                         or not restore and (request['checkpoint'] != previous or tx['checkpoint_ref'] != previous)):
            raise ValueError('segment_chain_mismatch')
        if tx['outcome'] == 'rollback_verified':
            continue
        if tx['outcome'] != 'committed':
            raise ValueError('broken_segment_chain')
        part = json.loads(tx['readback_json'], object_pairs_hook=_unique_fields)
        label = tx_id + '-end'
        if (type(part['segment']) is not int or part['segment'] != number
                or part['resume_ref'] != 'pyfluent-ckpt-' + label or not tx['checkpoint_ref']
                or type(part['restartable']) is not bool or type(part['pair_bytes']) is not int
                or part['pair_bytes'] <= 0 or not re.fullmatch('[0-9a-f]{64}', part['metadata_sha256'])
                or not isinstance(part['batches'], list) or any(row['tx_id'] != tx_id for row in part['batches'])
                or part['batches'] and part['batches'][-1]['last']['iter'] != part['last_iteration']):
            raise ValueError('invalid_segment_receipt')
        records[label] = part
        generation = owner['generation']
        previous = part['resume_ref']
    if records and (job['checkpoint'] != previous or job['segment'] != part['segment']
                    or job['last_committed_tx'] + '-end' != label):
        raise ValueError('segment_job_mismatch')
    return records


def transaction_request(preview: dict) -> dict:
    """Bind both ordinary and final segmented solves to the exact preview."""
    return {key: preview[key] for key in ('patch', 'compiled_ops', 'boundary_areas', 'expected_readback',
                                          'context', 'backend', 'snapshot_sha256')}


def checked_checkpoint(root: Path, record: dict) -> str:
    if 'segment' in record:
        store = RunStore(root)
        with store.read_snapshot() as view, view._connect() as conn:
            try:
                require_retained_checkpoint(conn, record['resume_ref'])
                if not view.verify_spec_snapshot_integrity()['ok']:
                    raise ValueError('invalid_spec_snapshot')
                records = segment_records(view, view.get_kv('solve_job'), view.list_transactions())
            except (RunStoreError, TypeError, KeyError) as exc:
                raise ValueError(f'checkpoint_unavailable:{exc}') from exc
            if records.get(record['resume_ref'].removeprefix('pyfluent-ckpt-')) != record:
                raise ValueError('checkpoint_record_changed')
    checkpoint_files(root, record)
    return record['resume_ref']


def checkpoint_files(root, record):
    """Return the exact verified members, never a glob or a filename prefix."""
    from ..post.cff_transfer import require_self_contained
    ref = record['resume_ref']
    name = ref.removeprefix('pyfluent-ckpt-')
    if not ref.startswith('pyfluent-ckpt-') or not name.replace('-', '').isalnum():
        raise ValueError('invalid_checkpoint_reference')
    directory = root / 'solve/checkpoints'
    sidecar = resolve_confined_path(directory / (name+'.ckpt.json'), [root], must_exist=True)
    payload = sidecar.read_bytes()
    if sha256(payload).hexdigest() != record['metadata_sha256']:
        raise ValueError('checkpoint_metadata_changed')
    meta = json.loads(payload, object_pairs_hook=_unique_fields)
    if meta['checkpoint_ref'] != ref:
        raise ValueError('checkpoint_ref_mismatch')
    if 'segment' in record and (meta['schema_version'] != 1 or not isinstance(meta['shadow_state'], dict)):
        raise ValueError('invalid_checkpoint_metadata')
    files = {}
    size = 0
    for kind in ('cas', 'dat'):
        filename = f'{name}.{kind}.h5'
        path = resolve_confined_path(directory / filename, [root], must_exist=True)
        if meta[kind+'_name'] != filename or sha256_file(path) != meta[kind+'_sha256']:
            raise ValueError('checkpoint_pair_changed')
        if 'segment' in record and kind == 'cas':
            with h5py.File(path, 'r') as case:
                require_self_contained(case)
                if 'meshes/1' not in case:
                    raise ValueError('invalid_checkpoint_mesh')
        size += path.stat().st_size
        files[filename] = meta[kind+'_sha256']
    files[sidecar.name] = record['metadata_sha256']
    if 'pair_bytes' in record and size != record['pair_bytes']:
        raise ValueError('checkpoint_size_mismatch')
    if 'segment' in record or record.get('last_iteration') is not None:
        with h5py.File(path, 'r') as data:
            require_self_contained(data)
            if 'segment' in record and 'results/1' not in data:
                raise ValueError('invalid_checkpoint_results')
            if data['settings/Case File'][0] != meta['cas_name'].encode():
                raise ValueError('checkpoint_case_mismatch')
            if record['last_iteration'] is None:
                return files
            raw = data['settings/Data Variables'][0]
            # After restart Fluent retains older solution points. Bind the count to this file, not position.
            entries = re.findall(rb'\((\d+) \(unsteady\? \. #f\).*?\(data-file \. "([^"]+)"\)', raw)
            steps = [int(n) for n, filename in entries if filename.replace(b'\\', b'/').split(b'/')[-1] == path.name.encode()]
            if type(record['last_iteration']) is not int or steps != [record['last_iteration']]:
                raise ValueError('checkpoint_iteration_mismatch')
    return files


class SegmentJournal:
    def __init__(self, guard, backend, preview, key):
        self.guard, self.backend = guard, backend
        self.store = guard.store
        self.key, self.digest = key, preview['preview_sha256']
        self.number = 0
        self.tx_id = self.before = None
        self.resume = None
        self.final_pending = False
        self.preview = preview
        self.pair_bytes = 0
        job = self.store.get_kv('solve_job')
        if job.get('resume_tx'):
            transactions = self.store.list_transactions()
            tx = next((t for t in reversed(transactions) if t['outcome'] == 'committed' and t['layer'] == 'solve'), None)
            if not tx:
                raise RunStoreError('invalid_resume_transaction')
            state = json.loads(tx['readback_json'])
            if (tx['status'] != 'committed' or tx['tx_id'] != job['resume_tx'] or
                    tx['preview_sha256'] != self.digest or not state['restartable'] or
                    tx['idempotency_key'] != f"{key}:part:{state['segment']}"):
                raise RunStoreError('invalid_resume_transaction')
            if preview['snapshot_sha256'] != self.store.get_kv('spec_snapshot_sha256'):
                raise RunStoreError('invalid_resume_snapshot')
            root = self.store.run_dir
            pins = _checkpoint_pins(root, tx['tx_id'] + '-end')
            checked_checkpoint(self.store.run_dir, state)
            self.pair_bytes = state['pair_bytes']
            self.number = sum(t['idempotency_key'].startswith(key + ':part:') for t in transactions)
            history = []
            for prior in transactions:
                if not prior['idempotency_key'].startswith(key + ':part:'):
                    continue
                if prior['outcome'] == 'rollback_verified':
                    continue
                if prior['outcome'] != 'committed' or prior['preview_sha256'] != self.digest:
                    raise RunStoreError('broken_segment_chain')
                part = json.loads(prior['readback_json'])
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
            # The new SDK session reads its hashes from the sidecar. Keep the
            # SQL-verified group pinned through the source probe and restore RPC.
            recheck = guard.recheck

            def recheck_restore():
                if recheck is not None:
                    recheck()
                require_checkpoint_pins(root, pins)

            self._original_recheck = recheck
            guard.recheck = recheck_restore

    def begin(self, operation, *, final=False):
        self.guard()
        if self.tx_id:
            raise RunStoreError('previous_segment_pending')
        reserve = self.guard.limits.get('min_free_disk_gb',0) * 1e9
        if shutil.disk_usage(self.store.run_dir).free < reserve + self.pair_bytes:
            raise RunStoreError('insufficient_checkpoint_space')
        if final:
            request = transaction_request(self.preview)
        else:
            request = dict(segment=self.number, operation=operation, checkpoint=self.before,
                           snapshot_sha256=self.preview['snapshot_sha256'])
            if operation == 'restore':
                request['resume_ref'] = self.resume['resume_ref']
        row, existed = self.store.begin_transaction(
            idempotency_key=self.key if final else f'{self.key}:part:{self.number}', layer='solve',
            preview_sha256=self.digest, request=request, worker=self.guard.worker,
            grant_id=self.guard.grant['grant_id'], required_actions=self.preview['context'].get('required_actions', ()))
        if existed:
            raise RunStoreError('segment_replay_forbidden')
        self.tx_id = self.guard.tx_id = row['tx_id']
        self.final_pending = final
        self.guard()
        if not self.before:
            ref = self.backend.source_checkpoint(self.tx_id, check=lambda: self.guard())
            if not isinstance(ref, str) or not ref.strip():
                raise ValueError('no_segment_checkpoint')
            # A stop during checkpointing forbids apply, not owned compensation.
            self.before = ref
            self.guard()

    def recovery_checkpoint(self, stage_index):
        """Only the committed trigger immediately before the pending adjustment is eligible."""
        previous = self.store.transaction_for_key(f'{self.key}:part:{self.number - 1}')
        if (not previous or previous['status'] != 'committed' or previous['resolution'] is not None
                or previous['layer'] != 'solve' or previous['preview_sha256'] != self.digest):
            raise ValueError('missing_valid_checkpoint')
        record = json.loads(previous['readback_json'], object_pairs_hook=_unique_fields)
        if (record['segment'] != self.number - 1 or record['stage'] != stage_index
                or record['restartable'] is not False or record['resume_ref'] != self.before
                or self.before != f"pyfluent-ckpt-{previous['tx_id']}-end"):
            raise ValueError('checkpoint_identity_mismatch')
        checkpoint_files(self.store.run_dir, record)
        return self.before

    def commit(self, state, *, restartable=True, objective_history=None, verify_end=None):
        self.guard()
        if self.backend.readback(['solution_available'])['solution_available'] is not True:
            raise ValueError('segment_solution_unavailable')
        started = time.monotonic()
        label = self.tx_id + '-end'
        self.guard()
        ref = self.backend.checkpoint(label)
        metadata = self.store.run_dir / 'solve/checkpoints' / (label + '.ckpt.json')
        pins = _checkpoint_pins(self.store.run_dir, label)
        self.pair_bytes = sum(p[-1] for rel, p in pins.items() if rel.endswith('.h5'))
        record = dict(state, segment=self.number, resume_ref=ref, metadata_sha256=sha256_file(metadata),
                      pair_bytes=self.pair_bytes, restartable=restartable, **self.guard.resources())
        if (ref != 'pyfluent-ckpt-' + label
                or self.preview['snapshot_sha256'] != self.store.get_kv('spec_snapshot_sha256')):
            raise ValueError('checkpoint_identity_mismatch')
        checkpoint_files(self.store.run_dir, record)
        if objective_history is not None:
            from ..post.study_metrics import gate_checkpoint
            spec = self.store.verify_spec_snapshot_integrity()['spec']
            gate_checkpoint(self.store.run_dir, label, spec, objective_history)
        if verify_end:
            verify_end()
        self.guard()
        record.update(checkpoint_elapsed_s=time.monotonic()-started, **self.guard.resources())
        self.store.commit_execution(self.tx_id, checkpoint_ref=self.before, readback=record,
                                    segment_pins=pins, binding_check=self.guard.recheck)
        if self.resume:
            self.guard.recheck = self._original_recheck
        self.tx_id = None
        self.before = ref
        self.number += 1

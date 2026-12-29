"""Retire superseded segment pairs, never arbitrary files in the checkpoint directory."""
from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import sqlite3
from typing import Any

from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, RunStoreError, grant_allows, sha256_file
from omp_platform.store._coordination import execution_fence
from omp_platform.store._lineage import checkpoint_dependencies, put
from omp_platform.store._schema import utc_now
from omp_platform.tx.segments import CHECKPOINT_SUFFIXES, CLEANUP_KEY, checkpoint_files, checkpoint_pin, segment_records
from omp_platform.tx.spec_compiler import _unique_fields
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


class CleanupError(RuntimeError):
    """Structured error raised when checkpoint cleanup preconditions fail."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


_INVALID = (KeyError, TypeError, ValueError, IndexError, OSError, sqlite3.Error, RunStoreError)
_FOLDER = 'solve/checkpoints/'


def _recovery_label(store):
    # Display tolerates legacy missing extensions; deletion needs even an explicit null.
    try:
        with store._connect() as db:
            row = db.execute("SELECT r.halted, k.value_json FROM recovery_state AS r "
                             "LEFT JOIN run_kv AS k ON k.key='recovery_state_ext' WHERE r.id=1").fetchone()
        if row is None:
            return None
        if row['halted'] != 0:
            raise CleanupError('recovery_halted', 'Preserve checkpoints while recovery is halted.')
        ref = json.loads(row['value_json'], object_pairs_hook=_unique_fields)['best_checkpoint_ref']
    except (ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        raise CleanupError('unverified_recovery_reference', 'Cannot establish the recovery checkpoint.') from exc
    if ref is None:
        return None
    if not isinstance(ref, str) or not ref.startswith('pyfluent-ckpt-'):
        raise CleanupError('unverified_recovery_reference', 'Unknown recovery checkpoint reference.')
    label = ref.removeprefix('pyfluent-ckpt-')
    if not label or any(not (c.isalnum() or c in '-_') for c in label):
        raise CleanupError('unverified_recovery_reference', 'Ambiguous recovery checkpoint label.')
    return label.lower()


def _dependencies(store, *, study=None):
    if store.has_unresolved_transactions():
        raise CleanupError('run_interrupted', 'Resolve pending or unknown-interrupted transactions first.')
    job = store.get_kv('solve_job')
    if job is not None and (not isinstance(job, dict) or job.get('state') != 'completed'):
        raise CleanupError('job_not_completed', 'Preserve recovery data until the solve job completes.')
    recovery = _recovery_label(store)
    anchor = store.verify_spec_snapshot_integrity()
    if not anchor['ok']:
        raise CleanupError('invalid_snapshot', 'Cannot establish checkpoint dependencies.')
    children, grant, window = set(), None, 0
    owners = {}
    if job:
        if not store.get_kv('task_lineage'):
            raise ValueError('checkpoint_identity_unverified')
        with store._connect() as conn:
            owners = dict(conn.execute("SELECT key,value_json FROM run_kv WHERE key GLOB 'task_tx:*' "
                                       "OR key GLOB 'task_owner:*' OR key GLOB 'artifact_group:solution:*'"))
        store.require_task_not_stopped(anchor)
        store.require_external_clear()
        children = checkpoint_dependencies(store)
        grant = store.get_active_grant()
        point = anchor['spec'].get('study_point')
        if point:
            if study is None:
                from .manager import ProjectError
                from ..studies.study import validate_binding
                try:
                    control, definition = validate_binding(store, point)
                except ProjectError as exc:
                    raise CleanupError('invalid_study_dependency', str(exc)) from exc
            else:
                # Full validation, including hashes of the project inputs, was
                # done before the fence. Only recheck the sealed control here.
                control = RunStore(study['root'])
                definition = control.get_kv('study')
            study = dict(root=control.run_dir, definition=definition,
                         decision=control.get_run_meta(flush_projections=False)['decision'])
            window = definition['plan']['iteration_window']
            if type(window) is not int or window < 1:
                raise ValueError('invalid_study_window')
    return dict(job=job, recovery=recovery, children=children, grant=grant, window=window, owners=owners, study=study,
                artifacts=store.list_artifacts(), transactions=store.list_transactions())


def _verified_final(store, state, targeted):
    from ..post.solve_evidence import verified_solution
    from ..store import FINAL_SOLUTION_FILES
    final = [a for a in state['artifacts'] if a['rel_path'].startswith('solve/final/')]
    if not final:
        raise CleanupError('final_artifact_missing', 'No registered final artifacts.')
    pins = {a['rel_path']: checkpoint_pin(store.run_dir, a['rel_path']) for a in final}
    job = state['job']
    if job or targeted:
        if not set(FINAL_SOLUTION_FILES.values()).issubset(pins):
            raise CleanupError('incomplete_final_set', 'A registered final pair and reload receipt are required.')
        _, source = verified_solution(store, verify_fields=True)
        terminal = next((t for t in state['transactions'] if t['tx_id'] == source['tx_id']), None)
        if (not job or job['detail'] != source['tx_id'] or not terminal
                or terminal['idempotency_key'] != job['job_id'] or terminal['preview_sha256'] != job['preview_sha256']):
            raise ValueError('wrong_terminal_job')
    for art in final:
        rel = art['rel_path']
        if (art['pruned'] or pins[rel][-1] != art['size_bytes']
                or (not job or rel not in FINAL_SOLUTION_FILES.values()) and sha256_file(store.run_dir / rel) != art['sha256']):
            raise CleanupError('final_artifact_hash_mismatch', f'Live SHA-256 or size mismatch for {rel}.')
    return [{k: a[k] for k in ('rel_path', 'sha256', 'size_bytes')} for a in final], pins


def _protected(records, state, keep):
    reasons = {key: 'retained_tail' for key in list(records)[-keep:]}
    # Retain the most recent restartable point even if later recovery measurements are not restartable.
    latest = next((k for k in reversed(records) if records[k]['restartable']), None)
    if latest:
        reasons[latest] = 'latest_restartable'
    if records:
        first = next(iter(records))
        if not records[first]['batches'] and records[first]['last_iteration'] is None:
            reasons[first] = 'setup'
    remaining = state['window']
    steps = set()
    for key in reversed(records):
        if not remaining:
            break
        part = records[key]
        if part['batches'] and part['last_iteration'] not in steps:
            reasons[key] = 'study_measurement'
            steps.add(part['last_iteration'])
            remaining -= 1
    for art in state['artifacts']:
        rel = art['rel_path'].lower().replace('\\', '/')
        if rel.startswith(_FOLDER):
            reasons[rel[len(_FOLDER):].split('.')[0]] = 'registered'
    if state['recovery']:
        reasons[state['recovery']] = 'best_recovery'
    return reasons


def _retirements(store):
    with store._connect() as conn:
        records = {key[len(CLEANUP_KEY):]: json.loads(raw, object_pairs_hook=_unique_fields)
                   for key, raw in conn.execute('SELECT key,value_json FROM run_kv WHERE key GLOB ?', (CLEANUP_KEY + '*',))}
        intents = {ref: json.loads(raw, object_pairs_hook=_unique_fields) for ref, raw in conn.execute(
            "SELECT target, detail_json FROM events WHERE action='checkpoint_retirement' AND phase='deliver'")}
    if records.keys() != intents.keys() or any(
            not isinstance(record, dict) or dict(record, status='intent') != intents[ref]
            for ref, record in records.items()):
        raise ValueError('checkpoint_retirement_mismatch')
    return records


def _plan(store, state, records, keep, free, target, retired, pins):
    root = store.run_dir
    directory = resolve_confined_path(root / _FOLDER, [root])
    reasons = {}
    if directory.is_dir():
        for path in directory.iterdir():
            reasons[_FOLDER + path.name] = 'unattributed'
    protected = _protected(records, state, keep)
    selected, interrupted, planned = [], [], 0
    if retired.keys() - {part['resume_ref'] for part in records.values()}:
        raise ValueError('orphan_cleanup_intent')
    for label, part in records.items():
        ref = part['resume_ref']
        prior = retired.get(ref)
        names = [label + ext for ext in CHECKPOINT_SUFFIXES]
        present = [name for name in names if _FOLDER + name in reasons]
        reason = protected.get(label)
        if prior is not None:
            if (prior['metadata_sha256'] != part['metadata_sha256'] or prior['resume_ref'] != ref
                    or prior['files'].keys() != set(names) or prior['files'][names[-1]] != part['metadata_sha256']):
                raise ValueError('checkpoint_retirement_mismatch')
            if prior['status'] == 'cleaned':
                if present:
                    raise ValueError('retired_checkpoint_reappeared')
                continue
            if prior['status'] != 'intent':
                raise ValueError('invalid_cleanup_intent')
            interrupted.append(ref)
        group = {_FOLDER + name: checkpoint_pin(root, _FOLDER + name) for name in present}
        if prior is not None:
            files = prior['files']
            if any(sha256_file(directory / name) != files[name] for name in present):
                raise ValueError('interrupted_checkpoint_changed')
        else:
            files = checkpoint_files(root, part)
            if len(present) != len(names):
                raise ValueError('checkpoint_group_incomplete')
        if state['children'].intersection(files.values()):
            reason = 'derived_run'
        if prior is not None and reason and reason != 'retained_tail':
            raise ValueError('retired_checkpoint_has_dependency')
        if prior is None and not reason and target is not None and free + planned >= target:
            reason = 'target_met'
        if prior is not None or not reason:
            reason = 'interrupted_cleanup' if prior else 'superseded'
            planned += sum(pin[-1] for pin in group.values())
            intent = dict(status='intent', resume_ref=ref, metadata_sha256=part['metadata_sha256'], files=files)
            selected.append((intent, group, prior))
        else:
            pins.update(group)
        reasons.update(dict.fromkeys(group, reason))
    return reasons, selected, interrupted, planned


def _event(conn, ref, status, detail, *, action='cleanup_checkpoints'):
    now = utc_now()
    conn.execute("INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                 "VALUES (?, 'deliver', ?, ?, 1, ?, ?)", (now, action, ref, status, json.dumps(detail)))
    conn.execute('UPDATE run_meta SET updated_utc=?, projection_dirty=1 WHERE id=1', (now,))


def _recheck(view, state, pins, group):
    try:
        if _dependencies(view, study=state['study']) != state:
            raise CleanupError('dependencies_changed', 'Checkpoint dependencies changed during cleanup.')
        for files in (pins, group):
            for rel, pin in files.items():
                if checkpoint_pin(view.run_dir, rel) != pin:
                    raise CleanupError('checkpoint_changed', f'File changed during cleanup: {rel}')
    except _INVALID as exc:
        raise CleanupError('dependencies_changed', f'Checkpoint dependencies changed: {exc}') from exc


def _retire(store, state, pins, intent, group, prior):
    ref = intent['resume_ref']
    key = CLEANUP_KEY + ref
    removed = []
    # Serialize with births, stop, Job and transaction publication. Long file
    # hashes were read outside the fence. A crash rolls back only the outcome;
    # the exact file set and digests remain durably reserved in the first commit.
    with execution_fence():
        with store._connect(write=True) as conn:
            view = store._read_view(conn)
            _recheck(view, state, pins, group)
            if view.get_kv(key) != prior:
                raise CleanupError('dependencies_changed', 'Checkpoint already retired by another cleanup.')
            if prior is None:
                put(conn, key, intent)
                _event(conn, ref, 'intent', intent, action='checkpoint_retirement')
        with store._connect(write=True) as conn:
            view = store._read_view(conn)
            _recheck(view, state, pins, group)
            if view.get_kv(key) != intent:
                raise CleanupError('dependencies_changed', 'Checkpoint reservation changed.')
            try:
                for rel, pin in group.items():
                    if checkpoint_pin(store.run_dir, rel) != pin:
                        raise CleanupError('checkpoint_changed', f'File changed during cleanup: {rel}')
                    (store.run_dir / rel).unlink()
                    removed.append(rel)
                if any((store.run_dir / _FOLDER / name).exists() for name in intent['files']):
                    raise CleanupError('checkpoint_not_deleted', 'Checkpoint retirement incomplete.')
            except (OSError, CleanupError) as exc:
                failure = exc
            except ValueError as exc:
                failure = CleanupError('checkpoint_changed', str(exc))
            else:
                failure = None
                put(conn, key, dict(intent, status='cleaned'))
            detail = dict(intent, status='intent' if failure else 'cleaned', deleted=removed, deleted_count=len(removed),
                          reclaimed_bytes=sum(group[rel][-1] for rel in removed))
            if failure:
                detail['failed'] = f'{type(failure).__name__}: {failure}'
            _event(conn, ref, 'partial' if failure else 'ok', detail)
    if failure:
        raise failure
    return removed


def cleanup_run(
    run_dir: str | Path,
    *,
    dry_run: bool = True,
    keep_latest_checkpoints: int = 0,
    require_final_artifacts: bool = True,
    target_free_gb: float | None = None,
    obsolete_segments: bool = False,
) -> dict[str, Any]:
    """Preview by default. Apply only authenticated superseded segment groups."""
    if type(keep_latest_checkpoints) is not int or keep_latest_checkpoints < 0:
        raise CleanupError('invalid_keep_count', 'keep_latest_checkpoints must be a non-negative integer.')
    if type(dry_run) is not bool or require_final_artifacts is not True:
        raise CleanupError('invalid_cleanup_policy', 'Final artifacts and explicit boolean dry_run required.')
    if type(obsolete_segments) is not bool or (obsolete_segments and target_free_gb is not None):
        raise CleanupError('invalid_cleanup_policy', 'Select either a free-space target or obsolete segments.')
    target = None
    if target_free_gb is not None:
        if type(target_free_gb) not in (int, float) or not 0 < target_free_gb < 1e10:
            raise CleanupError('invalid_disk_target', 'Expected a positive finite disk target in GB.')
        target = math.ceil(target_free_gb * 1e9)
    store = RunStore(run_dir)
    if not store.db_path.is_file():
        raise CleanupError('run_not_found', f'Run state.db not found in {store.run_dir}')
    free = shutil.disk_usage(store.run_dir).free
    try:
        with store.read_snapshot() as view:
            state = _dependencies(view)
            job = state['job']
            retired = _retirements(view)
            records = segment_records(view, job, state['transactions']) if job else {}
        verified, pins = _verified_final(store, state, obsolete_segments or target is not None)
        reasons, selected, interrupted, planned = _plan(store, state, records, max(1, keep_latest_checkpoints),
                                                       free, target, retired, pins)
    except _INVALID as exc:
        raise CleanupError('unverified_cleanup_evidence', str(exc)) from exc
    planned_rel = [rel for _, group, _ in selected for rel in group]
    deleted, reclaimed = [], 0
    if not dry_run:
        if job and not grant_allows(state['grant'], 'deliver'):
            raise CleanupError('permission_denied', 'Cleanup needs an active deliver scope.')
        if target is not None and free + planned < target:
            raise CleanupError('insufficient_reclaimable_space', 'Verified checkpoints cannot meet the disk target.')
        try:
            for intent, group, prior in selected:
                if prior is None and target is not None and shutil.disk_usage(store.run_dir).free >= target:
                    reasons.update(dict.fromkeys(group, 'target_met'))
                    continue
                removed = _retire(store, state, pins, intent, group, prior)
                deleted.extend(removed)
                reclaimed += sum(group[rel][-1] for rel in removed)
        finally:
            if selected:
                store._project_committed()
    after = shutil.disk_usage(store.run_dir).free if not dry_run else free
    excluded = set(planned_rel if dry_run else deleted)
    return dict(status='preview' if dry_run else 'cleaned', dry_run=dry_run,
                verdict=(Verdict.UNKNOWN.value if target is not None and after + (planned if dry_run else 0) < target
                         else MECHANICAL_MAX_VERDICT.value), run_dir=str(store.run_dir),
                verified_final_artifacts=verified, planned_delete=planned_rel, deleted=deleted,
                kept_checkpoints=[rel for rel in reasons if rel not in excluded], reasons=reasons,
                interrupted_cleanup=interrupted if dry_run else [], recovered_cleanup=[] if dry_run else interrupted,
                reclaim_bytes=planned, deleted_file_bytes=reclaimed,
                free_before_bytes=free, free_after_bytes=after, target_free_bytes=target,
                projected_shortfall_bytes=max(0, target - free - planned) if target is not None else None,
                remaining_shortfall_bytes=max(0, target - after) if target is not None else None)

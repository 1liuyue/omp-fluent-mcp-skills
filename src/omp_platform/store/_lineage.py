"""Execution identity: local birth pin, reciprocal membership and explicit parentage.

Bound Runs follow pinned references; legacy names also check local project ownership.
None denotes a pre-lineage ledger, not permission to start a new task.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from ..spec_identity import canonical_digest
from ._schema import RunStoreError, sha256_file, utc_now


def put(conn, key, value):
    conn.execute('INSERT OR REPLACE INTO run_kv VALUES (?,?,?)',
                 (key, json.dumps(value, allow_nan=False), utc_now()))


def record(conn, action, target, status, detail):
    conn.execute("INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                 "VALUES (?,'execution',?,?,1,?,?)",
                 (utc_now(), action, target, status, json.dumps(detail, allow_nan=False)))
    conn.execute('UPDATE run_meta SET projection_dirty=1 WHERE id=1')


def _family(snapshot):
    # Rebinding the same input bytes under another filename is not an independent instruction.
    source = snapshot['spec'].get('source') or {}
    return canonical_digest([snapshot.get('physical_sha256'), source.get('sha256'), source.get('data_sha256')])


def _host_source(project, run_id, spec_hash, attestation):
    if not isinstance(attestation, dict):
        raise RunStoreError('invalid_task_source')
    nonce = attestation.get('nonce')
    if not isinstance(nonce, str) or not nonce.strip():
        raise RunStoreError('invalid_task_source')
    return canonical_digest([str(project), run_id, spec_hash, nonce])


def _ledger(store, path):
    run = Path(path)
    if (not run.is_absolute() or run.parent.name != 'runs' or run.resolve() != run
            or (run / '.evidence/state.db').resolve() != run / '.evidence/state.db'
            or not (run / '.evidence/state.db').is_file()):
        raise RunStoreError('task_identity_unavailable')
    return type(store)(run)


def _birth(store):
    try:
        with store._connect() as conn:
            meta = conn.execute('SELECT run_id FROM run_meta WHERE id=1').fetchone()
            if not meta:
                # A database created before a rolled-back birth is not a legacy Run.
                raise RunStoreError('task_identity_unavailable')
            row = conn.execute("SELECT detail_json FROM events WHERE action='init_run' ORDER BY seq LIMIT 1").fetchone()
            pin = json.loads(row[0]).get('lineage_sha256') if row else None
            facts = {}
            if store._table_exists(conn, 'run_kv'):
                facts = {key: json.loads(raw) for key, raw in conn.execute(
                    "SELECT key,value_json FROM run_kv WHERE key IN ('task_lineage','spec_snapshot_sha256')")}
            binding = facts.get('task_lineage')
            if pin is None and binding is None:
                return None
            if (not isinstance(binding, dict) or canonical_digest(binding) != pin
                    or binding.get('run_dir') != str(store.run_dir) or binding.get('run_id') != store.run_dir.name
                    or binding.get('snapshot_sha256') != facts.get('spec_snapshot_sha256')
                    or meta[0] != store.run_dir.name):
                raise RunStoreError('task_identity_conflict')
            return binding
    except (sqlite3.Error, ValueError, TypeError, AttributeError) as exc:
        raise RunStoreError('task_identity_unavailable') from exc


def _member(binding):
    return dict(pin=canonical_digest(binding), run_dir=binding['run_dir'], family=binding['family'])


def _pending(binding):
    return dict(_member(binding), parent_sha256=binding['parent_sha256'], relationship=binding['relationship'])


def _registry_pin(members, pending):
    return canonical_digest(dict(members=members, pending=pending) if pending else members)


def _registry(conn, origin):
    # One read snapshot for both sets and the digest. Only authenticated pending
    # entries can be excluded from the executable membership or retried.
    rows = conn.execute("SELECT key,value_json FROM run_kv WHERE key GLOB 'task_member:*' "
                        "OR key GLOB 'task_pending:*' OR key='task_members_sha256'")
    members, pending, head = {}, {}, None
    try:
        for key, raw in rows:
            if key == 'task_members_sha256':
                head = json.loads(raw)
                continue
            kind, member = key.split(':')
            entry = json.loads(raw)
            if not isinstance(entry, dict) or not isinstance(entry.get('run_dir'), str):
                raise RunStoreError('task_identity_conflict')
            if kind == 'task_pending':
                if not {'pin', 'family', 'parent_sha256', 'relationship'} <= entry.keys():
                    raise RunStoreError('task_identity_conflict')
                pending[member] = entry
            else:
                members[member] = entry
        # B3 registries have only formal members and individual birth pins.
        if (pending or head is not None or origin['version'] >= 2) and head != _registry_pin(members, pending):
            raise RunStoreError('task_identity_conflict')
    except (ValueError, TypeError) as exc:
        raise RunStoreError('task_identity_conflict') from exc
    return members, pending


def _check_parent(binding, parent):
    if (not parent or binding['parent_run_id'] != parent['run_id']
            or binding['parent_sha256'] != canonical_digest(parent)
            or binding['task_id'] != parent['task_id'] or binding['root_dir'] != parent['root_dir']
            or binding['budget'] != parent['budget']):
        raise RunStoreError('task_identity_parent_mismatch')


def _authority(store):
    """Authenticate just this member against its root. Sibling loss cannot veto a stop."""
    binding = _birth(store)
    if binding is None:
        return store, None, None
    root = store if binding['root_dir'] == str(store.run_dir) else _ledger(store, binding['root_dir'])
    origin = binding if root is store else _birth(root)
    if (not origin or origin['root_dir'] != origin['run_dir'] or origin['parent_run_id'] is not None
            or origin['task_id'] != binding['task_id'] or origin['root_dir'] != binding['root_dir']):
        raise RunStoreError('task_identity_conflict')
    if root is not store and root.get_kv('task_member:' + binding['member_id']) != _member(binding):
        if root.get_kv('task_pending:' + binding['member_id']) == _pending(binding):
            raise RunStoreError('task_identity_unpublished')
        raise RunStoreError('task_identity_conflict')
    return root, binding, origin


def _resolve(store, family, dependents=None):
    root, binding, origin = _authority(store)
    if not binding:
        # A fresh unbound DB at a registered name is not a pre-lineage Run.
        # Only consult the same project's explicit registry, never another project tree.
        if store.run_dir.parent.name == 'runs' and store.get_kv('spec_snapshot_sha256'):
            _siblings(store, unbound=True)
        return store, None
    with root._connect() as conn:
        members, pending = _registry(conn, origin)
    if dependents is not None and pending:
        # A pending birth may carry a checkpoint digest that is not visible
        # yet. It is not an executable member, but deletion cannot ignore it.
        raise RunStoreError('task_identity_unpublished')
    # Every formal birth matters even when the current Run is the root, or the
    # sibling has different physics. Pending rows never enter this index.
    births = {origin['run_dir']: origin}
    if family is not None and root is not store and origin['family'] == binding['family']:
        family.append(root)
    for member_id, member in members.items():
        path = member['run_dir']
        sibling = store if path == binding['run_dir'] else _ledger(root, path)
        other = binding if sibling is store else _birth(sibling)
        if (path in births or not other or member_id != other['member_id'] or member != _member(other)
                or other['root_dir'] != origin['run_dir'] or other['task_id'] != origin['task_id']):
            raise RunStoreError('task_identity_conflict')
        births[path] = other
        if dependents is not None and sibling is not store:
            dependents.append((sibling, other))
        if family is not None and sibling is not store and other['family'] == binding['family']:
            family.append(sibling)
    for other in births.values():
        if other is not origin:
            _check_parent(other, births.get(other['parent_dir']))
    for path in origin['legacy_runs']:
        legacy = _ledger(root, path)
        if _birth(legacy) is not None:
            raise RunStoreError('task_identity_conflict')
        pin = origin.get('legacy_pins', {}).get(path)
        anchor = legacy.get_kv('spec_snapshot_sha256')
        if ((pin and anchor != pin) or (anchor and sha256_file(legacy.run_dir / 'input/spec-snapshot.json') != anchor)):
            raise RunStoreError('task_identity_conflict')
    return root, binding


def resolve_task(store, *, _family_ledgers=None):
    """Check the entire published membership, never promote or repair on read."""
    try:
        return _resolve(store, _family_ledgers)
    except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as exc:
        raise RunStoreError('task_identity_unavailable') from exc


def checkpoint_dependencies(store):
    """Only authenticated task members, including cross-project derivatives."""
    dependents = []
    _, binding = _resolve(store, None, dependents)
    if not binding:
        raise RunStoreError('checkpoint_identity_unverified')
    hashes = set()
    for sibling, other in dependents:
        anchor = sibling.verify_spec_snapshot_integrity()
        if not anchor['ok'] or not anchor.get('anchored'):
            raise RunStoreError('task_identity_unavailable')
        meta = sibling.get_run_meta(flush_projections=False)
        digest = meta['parent_checkpoint_sha256']
        if (other['relationship'] in ('checkpoint', 'remesh')
                and meta['parent_run_id'] != other['parent_run_id']):
            raise RunStoreError('checkpoint_identity_conflict')
        if meta['parent_run_id'] is not None:
            if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise RunStoreError('checkpoint_identity_unverified')
            if meta['parent_run_id'] == binding['run_id']:
                hashes.add(digest)
        if dependency := other.get('checkpoint_dependency'):
            if digest != dependency['sha256'] or meta['parent_run_id'] != dependency['run_id']:
                raise RunStoreError('checkpoint_identity_conflict')
        source = anchor['spec'].get('source') or {}
        # A different physical family can still restart from this pair.
        # Multiple saves can contain identical Case bytes. When a restart
        # identifies a pair, its Data (including Case name) selects the group.
        if digest := source.get('data_sha256') or source.get('sha256'):
            hashes.add(digest)
    return hashes


def require_enrollment(store, binding):
    """A published pin is not a reusable credential for initializing another database."""
    if not binding or binding['parent_run_id'] is None:
        return
    root = _ledger(store, binding['root_dir'])
    if root.get_kv('task_pending:' + binding['member_id']) != _pending(binding):
        raise RunStoreError('task_identity_unpublished')


def pending_member(store):
    """A complete local birth may still be waiting for its root's publication."""
    if not store.db_path.is_file():
        return None
    binding = _birth(store)
    if binding and binding['parent_run_id'] is not None:
        root = _ledger(store, binding['root_dir'])
        if root.get_kv('task_pending:' + binding['member_id']) == _pending(binding):
            return binding
    return None


def publish_member(store, binding):
    """Creation only, under execution_fence, after the final directory rename."""
    if not binding or binding['parent_run_id'] is None:
        return
    if _birth(_ledger(store, binding['run_dir'])) != binding or str(store.run_dir) != binding['run_dir']:
        raise RunStoreError('task_identity_conflict')
    parent = _ledger(store, binding['parent_dir'])
    root, ancestor = resolve_task(parent)
    _check_parent(binding, ancestor)
    member_id = binding['member_id']
    member = _member(binding)
    with root._connect(write=True) as conn:
        members, pending = _registry(conn, ancestor)
        if (member_id in members or any(m['run_dir'] == binding['run_dir'] for m in members.values())
                or pending.pop(member_id, None) != _pending(binding)):
            raise RunStoreError('task_identity_conflict')
        members[member_id] = member
        put(conn, 'task_member:' + member_id, member)
        put(conn, 'task_members_sha256', _registry_pin(members, pending))
        conn.execute('DELETE FROM run_kv WHERE key=?', ('task_pending:' + member_id,))


def _siblings(store, family=None, *, unbound=False):
    """Check project-local name ownership on every freeze. Match family only for implicit retries."""
    matches, independent, legacy = {}, {}, []
    for path in sorted(store.run_dir.parent.iterdir()):
        if path == store.run_dir or not (path / '.evidence/state.db').is_file():
            continue
        other = _ledger(store, path)
        binding = _birth(other)
        if binding and not binding['parent_run_id']:
            with other._connect() as conn:
                members, pending = _registry(conn, binding)
                if (any(Path(m['run_dir']) == store.run_dir for m in members.values()) or
                        unbound and any(Path(m['run_dir']) == store.run_dir for m in pending.values())):
                    raise RunStoreError('task_identity_conflict')
        elif binding and Path(binding['root_dir']) == store.run_dir:
            raise RunStoreError('task_identity_conflict')
        if family is None:
            continue
        if binding is None:
            # Filter once, at enrollment. Historical usage and stops stay attributable
            # even when a later child has different physics or a different filename.
            if other.get_kv('spec_snapshot_sha256'):
                anchor = other.verify_spec_snapshot_integrity()
                if not anchor['ok']:
                    raise RunStoreError('task_identity_unavailable')
                if _family(anchor) == family:
                    legacy.append(str(other.run_dir))
        elif binding['family'] == family:
            if binding['parent_run_id'] is not None and _ledger(store, binding['root_dir']).get_kv(
                    'task_pending:' + binding['member_id']) == _pending(binding):
                # Never choose an unpublished sibling as the parent of a retry.
                other = _ledger(store, binding['parent_dir'])
                _, binding = resolve_task(other)
            index = independent if binding['independent_source'] else matches
            index.setdefault(binding['task_id'], []).append(binding)
    # Never turn an independently sourced task into a fresh unbounded retry.
    selected = matches or independent
    resolved_matches = {}
    for task_id, candidates in selected.items():
        # Prefer unscoped root/members over study/point members so alphabetical ordering
        # never lets a single design point hijack an implicit refreeze.
        def _rank(b):
            if b['parent_run_id'] is None and not b.get('point_id') and not b.get('study_id'):
                return 0
            if not b.get('point_id') and not b.get('study_id'):
                return 1
            if not b.get('point_id'):
                return 2
            return 3

        candidates.sort(key=lambda b: (_rank(b), b['run_id']))
        best = candidates[0]
        if _rank(best) == 3:
            distinct_points = {c.get('point_id') for c in candidates if c.get('point_id')}
            if len(distinct_points) > 1:
                raise RunStoreError('task_identity_ambiguous')
        resolved_matches[task_id] = best
    return resolved_matches, legacy


def bind_task(store, snapshot, *, parent=None, relationship=None, independent_source=None, budget=None,
              published_run=None, study_core_seconds=None, checkpoint_dependency=None):
    """Called under the execution fence, before committing the child's snapshot and birth pin."""
    if snapshot['spec'].get('schema_version') not in (2, 3):
        # A legacy artifact fork carries a parent checkpoint, not an execution
        # identity. Never let a governed parent shed its task by downgrading.
        if (independent_source is not None or budget or
                parent and (relationship != 'checkpoint' or _birth(_ledger(store, parent)) is not None)):
            raise RunStoreError('task_requires_frozen_simulation')
        _siblings(store)
        return None
    run = Path(published_run or store.run_dir).resolve()
    if published_run and run.exists():
        raise RunStoreError('task_identity_conflict')
    family = _family(snapshot)
    source = None
    if parent is not None:
        # Cross-project links are only produced by explicit derivation paths.
        if relationship in ('checkpoint', 'remesh', 'design_point'):
            if Path(parent).parent != run.parent:
                raise RunStoreError('task_parent_outside_project')
        elif relationship not in ('continuation', 'workflow_grid', 'workflow_restart', 'time_refinement',
                                  'study_revision', 'regional_point'):
            raise RunStoreError('invalid_task_relationship')
    elif relationship not in (None, 'study', 'regional_study'):
        raise RunStoreError('task_parent_required')
    matches, legacy = _siblings(store, family if parent is None and independent_source is None else None)
    if independent_source is not None:
        if parent or relationship:
            raise RunStoreError('invalid_task_source')
        source = _host_source(run.parent.parent, run.name, snapshot['spec_sha256'], independent_source)
        relationship = 'independent'
    elif parent is None:
        if len(matches) > 1:
            raise RunStoreError('task_identity_ambiguous')
        if matches:
            previous = next(iter(matches.values()))
            root, _ = resolve_task(_ledger(store, previous['run_dir']))
            parent = previous['run_dir']
            if (root.run_dir.parent == run.parent and not previous['point_id']
                    and not previous['study_id'] and _birth(root)['family'] == family):
                parent = root.run_dir
            relationship = relationship or 'refreeze'
    parent_binding = instruction = None
    root = store
    if parent is not None:
        ancestor = _ledger(store, parent)
        root, parent_binding = resolve_task(ancestor)
        if relationship in ('workflow_restart', 'continuation', 'time_refinement'):
            # Inputs may have been copied before the retirement fence. Do not
            # link those bytes to a parent point that has since been retired.
            from ..tx.segments import CLEANUP_KEY
            source_spec = snapshot['spec'].get('source') or {}
            digest = source_spec.get('data_sha256') or source_spec.get('sha256')
            with ancestor._connect() as conn:
                for (raw,) in conn.execute('SELECT value_json FROM run_kv WHERE key GLOB ?', (CLEANUP_KEY + '*',)):
                    if digest in json.loads(raw)['files'].values():
                        raise RunStoreError('checkpoint_retired')
        if parent_binding is None:
            # Preserve historical attribution without inventing a user instruction.
            legacy.append(str(ancestor.run_dir))
            relationship = 'legacy_parent'
        else:
            if relationship != 'refreeze' and (stop := stop_receipt(root, parent_binding)):
                raise RunStoreError(stop['scope'] + '_stopped')
            instruction = ancestor.get_kv('task_instruction')
            source = parent_binding['independent_source']
            legacy = parent_binding['legacy_runs']
            if budget and budget != parent_binding['budget']:
                raise RunStoreError('task_budget_immutable')
            budget = parent_binding['budget']
    member = secrets.token_hex(16)
    if parent_binding:
        with root._connect() as conn:
            _, waiting = _registry(conn, parent_binding)
            for prior_id, intent in waiting.items():
                if Path(intent['run_dir']) == run:
                    if (intent['family'] != family or intent['parent_sha256'] != canonical_digest(parent_binding)
                            or intent['relationship'] != relationship):
                        raise RunStoreError('task_identity_conflict')
                    # An abandoned private stage has no rights. Reuse the logical
                    # enrollment, but only the new snapshot's pin may be published.
                    member = prior_id
                    break
    point = snapshot['spec'].get('study_point')
    study = (parent_binding or {}).get('study_id')
    branch = (parent_binding or {}).get('point_id')
    if relationship in ('study', 'regional_study'):
        study = member
    if point or relationship in ('regional_point', 'regional_study'):
        branch = member
    origin = parent_binding or {}
    study_limit = study_core_seconds if relationship == 'study' else origin.get('study_core_seconds')
    point_limit = point.get('reserved_core_seconds') if point else origin.get('point_core_seconds')
    identity = dict(version=2, task_id=parent_binding['task_id'] if parent_binding else 'task-' + secrets.token_hex(16),
                    member_id=member, run_id=run.name, run_dir=str(run), family=family,
                    root_dir=str(root.run_dir if parent_binding else run), relationship=relationship or 'original',
                    snapshot_sha256=snapshot['snapshot_file_sha256'], independent_source=source,
                    parent_dir=parent_binding['run_dir'] if parent_binding else None,
                    parent_run_id=parent_binding['run_id'] if parent_binding else None,
                    parent_sha256=canonical_digest(parent_binding) if parent_binding else None,
                    parent_instruction_id=instruction['instruction_id'] if instruction else None,
                    historical_usage_unknown=bool(legacy),
                    study_core_seconds=study_limit, point_core_seconds=point_limit,
                    study_id=study, point_id=branch, legacy_runs=legacy, budget=budget or {})
    if checkpoint_dependency:
        identity['checkpoint_dependency'] = checkpoint_dependency
    if parent_binding:
        # A retry can freeze identical bytes in the same second. A stale private
        # stage must not be interchangeable with the eventually published birth.
        identity['birth_id'] = secrets.token_hex(16)
        with root._connect(write=True) as conn:
            members, pending = _registry(conn, parent_binding)
            pending[member] = _pending(identity)
            put(conn, 'task_pending:' + member, pending[member])
            put(conn, 'task_members_sha256', _registry_pin(members, pending))
    elif legacy:
        identity['legacy_pins'] = {path: _ledger(store, path).get_kv('spec_snapshot_sha256') for path in legacy}
    return identity


def stop_receipt(root, binding):
    targets = [binding.get(name + '_id') for name in ('task', 'study', 'point')]
    with root._connect() as conn:
        row = conn.execute("SELECT detail_json FROM events WHERE phase='execution' AND action='task_stop' "
                           "AND target IN (?,?,?) ORDER BY CASE target WHEN ? THEN 0 WHEN ? THEN 1 ELSE 2 END LIMIT 1",
                           (*targets, *targets[:2])).fetchone()
    return json.loads(row[0]) if row else None


def request_stop(store, reason, scope=None):
    """Caller holds the fence. Commit the root barrier before attempting any local revocation."""
    root, binding, _ = _authority(store)
    if binding is None:
        if scope is not None:
            raise RunStoreError('task_identity_unavailable')
        return None
    scope = scope or ('point' if binding['point_id'] else 'study' if binding['study_id'] else 'task')
    if scope not in ('task', 'study', 'point') or not binding.get(scope + '_id'):
        raise RunStoreError('invalid_stop_scope')
    target = binding[scope + '_id']
    detail = dict(task_id=binding['task_id'], scope=scope, state='requested', run_id=binding['run_id'],
                  member_id=binding['member_id'], reason=reason, requested_utc=utc_now(),
                  instruction_id=(store.get_kv('task_instruction') or {}).get('instruction_id'))
    with root._connect(write=True) as conn:
        record(conn, 'task_stop', target, 'requested', detail)
    return detail

"""The filesystem side of a publication. Only the database decides whether it committed."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import time

from ..security.paths import file_stamp, resolve_confined_path
from ..spec_identity import canonical_digest
from ._coordination import try_lock
from ._schema import RunStoreError, sha256_file


PENDING = 'artifact_pending'


def destination(root, rel):
    """Require a unique portable relative name, including on a case-insensitive volume."""
    if (not isinstance(rel, str) or '\\' in rel or ':' in rel or '\x00' in rel
            or any(not p or p.endswith((' ', '.')) or re.fullmatch(
                r'(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\..*)?', p) for p in rel.split('/'))):
        raise RunStoreError('invalid_artifact_path')
    path = resolve_confined_path(root / rel, [root])
    if path.relative_to(root).as_posix() != rel:
        raise RunStoreError('artifact_path_conflict')
    return path


def stamp(path):
    return file_stamp(path, exclusive=True)


def _matches(path, recorded, expected):
    # A same-length edit can share the original change tick and restored mtime.
    return stamp(path) == recorded and sha256_file(path) == expected and stamp(path) == recorded


def describe(path, rel, role, producer, expected=None):
    if not path.is_file():
        raise RunStoreError('artifact_file_missing:' + rel)
    before = stamp(path)
    digest = sha256_file(path)
    if before != stamp(path) or (expected is not None and digest != expected):
        raise RunStoreError('artifact_changed:' + rel)
    return dict(rel_path=rel, role=role, sha256=digest, size_bytes=before[2], producer=producer), before


@contextmanager
def publication_lock(store):
    """Per-Run, not the workstation fence. Hold only for repair or local installation."""
    lock = destination(store.run_dir, '.evidence/publication.lock')
    with lock.open('a+b') as stream:
        deadline = time.monotonic() + 10
        while not try_lock(stream):
            if time.monotonic() >= deadline:
                raise RunStoreError('publication_busy')
            time.sleep(.01)
        yield


def directory(store, token):
    if not isinstance(token, str) or not re.fullmatch('[a-f0-9]{32}', token):
        raise RunStoreError('invalid_publication_identity')
    return destination(store.run_dir, '.evidence/publications/' + token)


def _same_file(path, identity):
    return path.is_file() and list(stamp(path)[:2]) == identity


def restore(store):
    """Compensate only our uncommitted renames. Never adopt an orphan or delete a stranger."""
    intent = store.get_kv(PENDING)
    if intent is None:
        return False
    if not isinstance(intent, dict) or intent.get('pin') != canonical_digest(intent.get('plan')):
        raise RunStoreError('publication_intent_invalid')
    plan = intent['plan']
    staging = directory(store, plan['token'])
    for index, row in reversed(list(enumerate(plan['moves']))):
        dest = destination(store.run_dir, row['rel_path'])
        old = destination(staging, 'previous/' + str(index))
        # If an earlier recovery already restored this path, leave it alone.
        if dest.is_file() and row['old'] and sha256_file(dest) == row['old']:
            continue
        if dest.exists() and (not _same_file(dest, row['identity']) or sha256_file(dest) != row['sha256']):
            raise RunStoreError('publication_recovery_conflict:' + row['rel_path'])
        if row['old']:
            if not old.is_file() or sha256_file(old) != row['old']:
                raise RunStoreError('publication_backup_missing:' + row['rel_path'])
            os.replace(old, dest)
        elif dest.exists():
            candidate = row.get('restore_candidate')
            if candidate:
                target = destination(store.run_dir, candidate)
                if (not candidate.startswith('.evidence/solutions/') or target.name != dest.name or target.exists()):
                    raise RunStoreError('publication_recovery_conflict:' + row['rel_path'])
                os.replace(dest, target)
            else:
                dest.unlink()
    with store._connect(write=True) as conn:
        if store._read_view(conn).get_kv(PENDING) != intent:
            raise RunStoreError('publication_intent_changed')
        conn.execute('DELETE FROM run_kv WHERE key=?', (PENDING,))
    return True


def recover_publication(store):
    """Explicit repair, or before another writer enters. Readers never call this."""
    if store.get_kv(PENDING) is None:
        return False
    with publication_lock(store):
        return restore(store)


def prepare(store, token, files, sources, originals):
    """Build a reversible plan without holding a SQLite writer or the execution fence."""
    staging = directory(store, token)
    moves, changes, pins = [], [], {}
    for item, (source, recorded) in zip(files, sources, strict=True):
        rel = item['rel_path']
        dest = destination(store.run_dir, rel)
        resolve_confined_path(source, [store.run_dir], must_exist=True)
        expected = item['sha256']
        if not _matches(source, recorded, expected):
            raise RunStoreError('artifact_changed:' + rel)
        if source == dest:
            pins[dest] = (recorded, expected)
            continue  # Unselected, transaction-private file. SQL is its publication point.
        old = originals.get(rel)
        saved, before = None, None
        if dest.exists():
            if not old or old['pruned']:
                raise RunStoreError('protected_artifact_destination:' + rel)
            before = stamp(dest)
            saved = sha256_file(dest)
            if before != stamp(dest) or saved != old['sha256']:
                raise RunStoreError('artifact_previous_changed:' + rel)
            if saved == expected:
                pins[dest] = (before, expected)
                continue
            backup = destination(staging, 'previous/' + str(len(moves)))
            backup.parent.mkdir(exist_ok=True)
            # Delivery revisions are small. Do not hardlink an editable live destination.
            shutil.copyfile(dest, backup)
            if sha256_file(backup) != saved:
                raise RunStoreError('artifact_previous_changed:' + rel)
        dest.parent.mkdir(parents=True, exist_ok=True)
        moves.append(dict(rel_path=rel, old=saved, sha256=expected, identity=list(recorded[:2])))
        # A rejected SQL registration may be retried while this exact transaction still owns the files.
        private = source.relative_to(store.run_dir).as_posix()
        if private.startswith('.evidence/solutions/'):
            moves[-1]['restore_candidate'] = private
        changes.append((source, recorded, expected, dest, before, saved))
    plan = dict(token=token, moves=moves)
    return dict(plan=plan, pin=canonical_digest(plan)), changes, pins


def install(store, changes):
    pins = {}
    for source, recorded, expected, dest, before, saved in changes:
        resolve_confined_path(source, [store.run_dir], must_exist=True)
        if not _matches(source, recorded, expected):
            raise RunStoreError('publication_basis_changed')
        resolve_confined_path(dest, [store.run_dir])
        if before is not None and (not dest.exists() or not _matches(dest, before, saved)):
            raise RunStoreError('publication_basis_changed')
        if stamp(source) != recorded or (stamp(dest) if dest.exists() else None) != before:
            raise RunStoreError('publication_basis_changed')
        os.replace(source, dest)
        installed = stamp(dest)
        if installed[:4] != recorded[:4] or sha256_file(dest) != expected or stamp(dest) != installed:
            raise RunStoreError('artifact_changed_after_replace')
        pins[dest] = (installed, expected)
    return pins


def check_pins(store, pins):
    for path, (recorded, expected) in pins.items():
        resolve_confined_path(path, [store.run_dir], must_exist=True)
        if not _matches(path, recorded, expected):
            raise RunStoreError('artifact_changed_at_commit')

"""Group publication: reusable files are candidates until a single RunStore commit.

No filesystem/SQLite ACID assumption. A short, durable rename plan precedes
installation. The same commit that binds producers removes the plan. Recovery
can only undo that plan, never infer a successful producer from files on disk.
"""
from __future__ import annotations

import json
from pathlib import Path
import secrets
import shutil
import sqlite3

from ..security.paths import resolve_confined_path
from ..spec_identity import canonical_digest
from . import _publish_files as disk
from ._coordination import execution_fence
from ._lineage import put
from ._schema import FINAL_SOLUTION_FILES, RunStoreError, utc_now


_TX = {'solution', 'setup', 'mesh', 'snapshot'}
_EDITABLE = {'report', 'figures', 'study'}
_PREFIX = 'artifact_group:'
_INVALID = 'publication_binding_invalid'


def _key(kind, tx_id, target=None):
    suffix = canonical_digest(target) if kind == 'geometry' else tx_id
    return _PREFIX + kind + (':' + suffix if suffix else '')


def _transaction(tx):
    return canonical_digest({k: tx[k] for k in ('tx_id', 'layer', 'idempotency_key', 'preview_sha256',
                                                 'request_json', 'readback_json', 'checkpoint_ref')})


def _verified_identity(conn, row):
    """Compare immutable birth/claim facts, not the latest (possibly retired) Grant."""
    def observed(key):
        result = conn.execute('SELECT value_json FROM run_kv WHERE key=?', (key,)).fetchone()
        return json.loads(result[0]) if result else None

    binding = observed('task_lineage') or {}
    if any(row[field] != binding.get(field) for field in ('task_id', 'member_id')):
        return False
    if row['tx_id']:
        claim = observed('task_tx:' + row['tx_id'])
        if not claim or row['owner_sha256'] != canonical_digest(claim):
            return False
        if not claim.get('direct') and claim != observed('task_owner:' + claim['worker']):
            return False
    return True


def read_publications(conn):
    """Only legacy absence is None. A missing index for a recorded commit is damage."""
    groups = {}
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='run_kv'").fetchone():
        return groups
    heads = {key: raw for key, raw in conn.execute(
        "SELECT target,detail_json FROM events e WHERE phase='publication' AND action='publish' ORDER BY seq")}
    pins = {key: raw for key, raw in conn.execute(
        "SELECT key,value_json FROM run_kv WHERE key GLOB 'artifact_group:*'")}
    birth = conn.execute("SELECT detail_json FROM events WHERE action='init_run' ORDER BY seq LIMIT 1").fetchone()
    for key in pins.keys() | heads.keys():
        try:
            row = json.loads(pins[key])
            if (not isinstance(row, dict) or row != json.loads(heads[key]) or not birth
                    or row['birth'] != canonical_digest(json.loads(birth[0]))
                    or _key(row['kind'], row.get('tx_id'), row.get('target')) != key
                    or not _verified_identity(conn, row)
                    or row['publication_id'] != canonical_digest({k: v for k, v in row.items() if k != 'publication_id'})):
                raise ValueError(_INVALID)
            groups[key] = row
        except (KeyError, TypeError, ValueError):
            groups[key] = {'error': _INVALID}
    return groups


def verified_group(store, kind, *, tx_id=None):
    """Verify registered membership and transaction association, not current file bytes."""
    if hasattr(store, 'read_snapshot') and store._reader is None:
        with store.read_snapshot() as view:
            return verified_group(view, kind, tx_id=tx_id)
    if hasattr(store, 'publications'):
        groups = store.publications
    else:
        with store._connect() as conn:
            groups = read_publications(conn)
    key = _key(kind, tx_id)
    row = groups.get(key)
    if row is None:
        if kind in ('solution', 'mesh') and any(k.startswith(_key(kind, None) + ':') for k in groups):
            raise ValueError(_INVALID)
        return None
    if (row.get('error') or row['run_id'] != store.get_run_meta(flush_projections=False)['run_id']
            or row.get('snapshot_sha256') != store.get_kv('spec_snapshot_sha256')):
        raise ValueError(_INVALID)
    artifacts = {a['rel_path']: a for a in store.list_artifacts()}
    for expected in row['files']:
        entry = artifacts.get(expected['rel_path'])
        if not entry or entry['pruned'] or any(entry.get(k) != v for k, v in expected.items()):
            raise ValueError(_INVALID)
    if tx_id:
        tx = next((t for t in store.list_transactions() if t['tx_id'] == tx_id), None)
        if not tx or tx['outcome'] != 'committed' or _transaction(tx) != row['transaction_sha256']:
            raise ValueError(_INVALID)
    return row


def _pin(store):
    job = store.get_kv('solve_job') or {}
    binding = store.get_kv('task_lineage') or {}
    with store._connect() as conn:
        birth = conn.execute("SELECT detail_json FROM events WHERE action='init_run' ORDER BY seq LIMIT 1").fetchone()
        if not birth:
            raise RunStoreError('run_identity_unavailable')
    return dict(run_id=store.get_run_meta(flush_projections=False)['run_id'], birth=canonical_digest(json.loads(birth[0])),
                task_id=binding.get('task_id'), member_id=binding.get('member_id'),
                instruction_id=(store.get_kv('task_instruction') or {}).get('instruction_id'),
                snapshot_sha256=store.get_kv('spec_snapshot_sha256'),
                job_id=job.get('job_id'), generation=job.get('generation'), worker=job.get('worker'),
                grant_id=(store.get_active_grant() or {}).get('grant_id'))


def _check_kind(kind, rel, role, producer):
    if kind in _TX:
        if producer != 'cfd_transaction':
            raise RunStoreError('invalid_transaction_producer')
        if kind == 'solution' and FINAL_SOLUTION_FILES.get(role) != rel:
            raise RunStoreError('protected_final_path')
    elif kind == 'external':
        if (not producer.strip() or producer.strip().casefold() in {
                'cfd_transaction', 'figure_render', 'render_worker', 'omp_platform.post.report', 'study', 'geometry_prepare'
        } or not rel.startswith('solve/final/') or role not in ('final_case', 'final_data', 'transcript')):
            raise RunStoreError('reserved_producer')
    elif kind == 'report':
        if (rel, role, producer) != ('result/report.md', 'report', 'omp_platform.post.report'):
            raise RunStoreError('invalid_report_identity')
    elif kind == 'figures':
        if not rel.startswith('result/figures/') or producer not in ('figure_render', 'render_worker'):
            raise RunStoreError('invalid_figure_identity')
    elif kind == 'study':
        if not rel.startswith('result/') or not (producer == 'study' or producer == 'render_worker'
                and role in ('figure_image', 'figure_pdf', 'figure_svg', 'figure_manifest')):
            raise RunStoreError('invalid_study_identity')
    elif (kind != 'geometry' or not rel.startswith('setup/geometry/') or role != 'prepared_geometry'
          or producer != 'geometry_prepare'):
        raise RunStoreError('invalid_artifact_identity')
    if kind not in ('external', 'solution') and (role in FINAL_SOLUTION_FILES or rel.casefold().startswith('solve/final/')):
        raise RunStoreError('protected_final_artifact')


class Publication:
    """A producer pins its execution and previous revision before doing slow work."""

    def __init__(self, store, kind, producer, *, tx_id=None, dependencies=None, grant_id=None, guard=None, target=None):
        if bool(tx_id) != (kind in _TX) or store._reader is not None:
            raise RunStoreError('invalid_publication_scope')
        self.store, self.kind, self.producer = store, kind, producer
        self.dependencies, self.guard = dependencies or {}, guard
        self.tx_id = tx_id
        if (kind == 'geometry') != (target is not None):
            raise RunStoreError('invalid_publication_target')
        self.target = target
        self.key = _key(kind, tx_id, target)
        self.installed_guard = None
        self.files, self.sources = [], []
        self.token = secrets.token_hex(16)
        self.stage = disk.directory(store, self.token)
        with store.read_snapshot() as view:
            self.pin = _pin(view)
            self.previous = view.get_kv(self.key)
        if grant_id is not None and grant_id != self.pin['grant_id']:
            raise RunStoreError('execution_interval_changed')
        self.keep = False

    def __enter__(self):
        if self.kind in {'figures', 'study'}:
            with self.store.read_snapshot() as view, view._connect() as conn:
                self._check(view, conn)
        disk.recover_publication(self.store)
        self.stage.mkdir(parents=True, exist_ok=False)
        return self

    def __exit__(self, *_):
        if not self.keep:
            shutil.rmtree(self.stage, ignore_errors=True)

    def add(self, rel_path, role, *, path=None, expected_sha256=None, producer=None):
        rel = str(rel_path)
        dest = disk.destination(self.store.run_dir, rel)
        producer = producer or self.producer
        _check_kind(self.kind, rel, role, producer)
        if self.target is not None and self.target != rel:
            raise RunStoreError('invalid_publication_target')
        if any(item['rel_path'].casefold() == rel.casefold() for item in self.files):
            raise RunStoreError('artifact_path_conflict')
        source = Path(path) if path is not None else self.stage / rel
        if source != dest:
            root = solution_stage(self.store, self.tx_id) if self.kind == 'solution' else self.stage
            source = resolve_confined_path(source, [root], must_exist=True)
        row, before = disk.describe(source, rel, role, producer, expected_sha256)
        self.files.append(row)
        self.sources.append((source, before))
        return dict(row)

    def _check(self, view, conn):
        if self.pin != _pin(view):
            raise RunStoreError('publication_owner_changed')
        if self.kind == 'external':
            if (self.pin['snapshot_sha256'] or self.pin['task_id'] or view.has_activated_grant() or
                    view.get_kv('solve_job') or view.list_transactions()):
                raise RunStoreError('controlled_run_requires_separate_external_import')
            return
        if self.tx_id:
            from ._transactions import _verify_publication
            if not view.get_kv('task_tx:' + self.tx_id):
                raise RunStoreError('transaction_owner_unverified')
            _verify_publication(view, conn, self.tx_id, 'committed')
            self.store.require_external_clear(continuing=True)
            return
        if view.has_unresolved_transactions():
            raise RunStoreError('unresolved_transaction')
        anchor = view.verify_spec_snapshot_integrity()
        view.require_task_not_stopped(anchor)
        grant = self.pin['grant_id']
        if grant:
            view.require_current_grant(grant, ['mesh' if self.kind == 'geometry' else 'deliver'])
        elif (self.kind != 'report' and anchor.get('anchored')) or view.has_activated_grant():
            raise RunStoreError('execution_interval_changed')
        if self.kind != 'report':
            if not anchor.get('ok'):
                raise RunStoreError('invalid_spec_snapshot')
            self.store.require_external_clear(continuing=True)
        job = view.get_kv('solve_job')
        if job and job.get('state') in ('running', 'paused', 'interrupting'):
            view.verify_execution_owner(job.get('worker'), running=True)

    def commit(self, *, action=None, detail=None, target=None, phase='deliver'):
        if self.tx_id:
            raise RunStoreError('transaction_publication_requires_finalize')
        self._commit(event=(phase, action, target, detail) if action else None)
        return [dict(item) for item in self.files]

    def _validate(self, view, conn):
        self._check(view, conn)
        prior = read_publications(conn).get(self.key)
        if prior and prior.get('error'):
            raise RunStoreError(_INVALID)
        by_name = {a['rel_path']: a for a in view.list_artifacts()}
        if prior and any((old := by_name.get(item['rel_path'])) is None or old['pruned'] or
                         not item.items() <= old.items() for item in prior['files']):
            raise RunStoreError(_INVALID)
        for item, (src, _) in zip(self.files, self.sources, strict=True):
            rel = item['rel_path']
            old = by_name.get(rel)
            if src == self.store.run_dir / rel and self.kind in _EDITABLE and (
                    not old or old['pruned'] or not item.items() <= old.items()):
                raise RunStoreError('unpublished_artifact_source:' + rel)
            if old and (old['role'], old['producer']) != (item['role'], item['producer']):
                raise RunStoreError('protected_artifact_identity:' + rel)
        if prior and prior['files'] == self.files and prior['dependencies'] == self.dependencies:
            return by_name, True
        if prior != self.previous:
            raise RunStoreError('publication_revision_changed')
        if prior and self.kind not in _EDITABLE:
            raise RunStoreError('protected_final_artifact' if self.kind == 'external' else 'publication_conflict')
        if self.kind == 'external' and any(p.casefold().startswith('solve/final/') for p in by_name):
            raise RunStoreError('protected_final_artifact')
        return by_name, False

    def _record(self, conn, finalize, event):
        view = self.store._read_view(conn)
        self._check(view, conn)
        if view.get_kv(self.key) != self.previous:
            raise RunStoreError('publication_revision_changed')
        now = utc_now()
        for item in self.files:
            self.store._record_artifact(conn, item, now)
        tx = finalize(conn) if finalize else None
        meter = self.store.execution_meter
        row = dict(version=1, kind=self.kind, tx_id=self.tx_id, files=self.files,
                   dependencies=self.dependencies, **self.pin,
                   previous=self.previous['publication_id'] if self.previous else None,
                   attempt_id=meter.item['attempt_id'] if meter else None)
        if self.target is not None:
            row['target'] = self.target
        if tx is not None:
            row['owner_sha256'] = canonical_digest(view.get_kv('task_tx:' + self.tx_id))
            row['transaction_sha256'] = _transaction(tx)
        row['publication_id'] = canonical_digest(row)
        put(conn, self.key, row)
        conn.execute("INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                     "VALUES (?,'publication','publish',?,1,'committed',?)",
                     (now, self.key, json.dumps(row, allow_nan=False)))
        if event:
            phase, action, target, detail = event
            conn.execute("INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                         "VALUES (?,?,?,?,1,'ok',?)", (now, phase, action, target, json.dumps(detail, allow_nan=False)))
        conn.execute('DELETE FROM run_kv WHERE key=?', (disk.PENDING,))
        conn.execute('UPDATE run_meta SET updated_utc=?,projection_dirty=1 WHERE id=1', (now,))
        self._check(view, conn)
        return row, tx

    def _commit(self, *, finalize=None, event=None):
        if not self.files:
            raise RunStoreError('publication_empty')
        with disk.publication_lock(self.store):
            disk.restore(self.store)
            with self.store.read_snapshot() as view, view._connect() as conn:
                originals, duplicate = self._validate(view, conn)
            intent, changes, pins = disk.prepare(self.store, self.token, self.files, self.sources, originals)
            if duplicate and self.tx_id:
                raise RunStoreError('transaction_already_published')
            row = tx = None
            try:
                with execution_fence():
                    if self.guard:
                        self.guard()
                    if changes:
                        self.keep = True
                        with self.store._connect(write=True) as conn:
                            self._check(self.store._read_view(conn), conn)
                            put(conn, disk.PENDING, intent)
                        pins.update(disk.install(self.store, changes))
                    with self.store._connect(write=True) as conn:
                        if duplicate:
                            # Re-materializing missing bytes must not invent another producer or event.
                            _, same = self._validate(self.store._read_view(conn), conn)
                            if not same:
                                raise RunStoreError('publication_revision_changed')
                            if changes:
                                conn.execute('DELETE FROM run_kv WHERE key=?', (disk.PENDING,))
                        else:
                            row, tx = self._record(conn, finalize, event)
                        if self.installed_guard:
                            self.installed_guard()
                        disk.check_pins(self.store, pins)
            except BaseException:
                # A failed COMMIT acknowledgement is not proof of rollback.
                try:
                    durable = row is not None and self.store.get_kv(self.key) == row
                    if not durable:
                        disk.restore(self.store)
                except (sqlite3.Error, RunStoreError, ValueError, OSError) as exc:
                    raise PublicationUncertain('publication_reconciliation_required') from exc
                self.keep = False
                if not durable:
                    raise
            self.keep = False
            if tx is None and not duplicate:
                self.store._project_committed()
            return tx


class PublicationUncertain(RunStoreError):
    """Do not compensate an external action when its commit cannot be established."""



def solution_stage(store, tx_id):
    """An in-flight solver writes only its own transaction's unpublished candidates."""
    if not tx_id or '/' in tx_id:
        raise RunStoreError('invalid_solution_origin')
    return disk.destination(store.run_dir, '.evidence/solutions/' + tx_id)


def solution_origin(store, tx_id):
    return dict(run_id=store.get_run_meta()['run_id'], tx_id=tx_id,
                snapshot_sha256=store.get_kv('spec_snapshot_sha256'))


def terminal_publication(store, tx_id, readback, stack):
    """Prepare the terminal group; no registration precedes the terminal SQL transaction."""
    with store._connect() as conn:
        tx = conn.execute('SELECT request_json FROM transactions WHERE tx_id=?', (tx_id,)).fetchone()
    if not tx:
        raise RunStoreError('unknown_transaction')
    request = json.loads(tx[0])
    patch = request.get('patch')
    if readback.get('manual_control') == 'save_reload':
        pub = stack.enter_context(Publication(store, 'snapshot', 'cfd_transaction', tx_id=tx_id))
        for name, role in (('final.cas.h5', 'snapshot_case'), ('final.dat.h5', 'snapshot_data'),
                           ('reload-receipt.json', 'snapshot_reload_receipt')):
            rel = f'solve/snapshots/{tx_id}/{name}'
            pub.add(rel, role, path=store.run_dir / rel)
    elif readback.get('regional_case_reloaded') and patch == {'regional_setup': True}:
        pub = stack.enter_context(Publication(store, 'setup', 'cfd_transaction', tx_id=tx_id))
        rel = f'setup/physics/{tx_id}/configured.cas.h5'
        pub.add(rel, 'configured_case', path=store.run_dir / rel, expected_sha256=readback['configured_case_sha256'])
    elif readback.get('final_verified') is True and patch == {'solve_spec': True}:
        pub = stack.enter_context(Publication(store, 'solution', 'cfd_transaction', tx_id=tx_id))
        # Only the transaction directory can supply a new solution. Legacy files are read-only evidence.
        root = solution_stage(store, tx_id)
        if not root.is_dir():
            raise RunStoreError('missing_transaction_solution_stage')
        for role, rel in FINAL_SOLUTION_FILES.items():
            pub.add(rel, role, path=root / Path(rel).name)
        hashes = {a['role']: a['sha256'] for a in pub.files}
        receipt = json.loads((root / 'reload-receipt.json').read_bytes())
        if (receipt.get('cas_sha256') != hashes['final_case'] or receipt.get('dat_sha256') != hashes['final_data']
                or not all(receipt.get(k) is True for k in ('finite_ok', 'reloaded', 'final_verified'))):
            raise RunStoreError('artifact_pair_mismatch')
        if receipt.get('publication_origin') != solution_origin(store, tx_id):
            raise RunStoreError('solution_origin_mismatch')
        pub.dependencies = dict(source_sha256=readback.get('source_sha256'))
        readback = dict(readback, publication_version=1, final_artifacts=hashes)
    else:
        return None, readback
    return pub, readback

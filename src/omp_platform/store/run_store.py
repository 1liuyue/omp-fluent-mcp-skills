"""SQLite-backed RunStore (single write authority) and deterministic read-only projections.

Design invariants (v4.2):
- ``.evidence/state.db`` is the ONLY write authority for run metadata, monotonic event seq,
  out-of-band Permission Grants, gates, Saga transactions, artifacts, and session_layers.
- Local NTFS/ext4 uses ``journal_mode=WAL`` + ``synchronous=FULL`` + ``busy_timeout=5000``;
  synced cloud folders (OneDrive/Dropbox/iCloud) warn and degrade to ``journal_mode=DELETE``;
  UNC network shares are rejected fail-closed.
- ``run.json``, ``manifest.json``, ``README.md``, and ``.evidence/events.jsonl`` are
  deterministic read-only projections guarded by ``projection_dirty`` in ``state.db``.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..security.paths import _is_reparse_or_symlink, resolve_confined_path
from ..spec_identity import canonical_digest, identity_fields, verify_identity
from ..verdicts import HUMAN_DECISION_VERDICTS, Verdict
from ._grants import _GrantsMixin
from ._lineage import put, require_enrollment, resolve_task
from .projections import _ProjectionsMixin
from ._schema import (
    FINAL_SOLUTION_FILES,
    PROJECTION_SCHEMA_VERSION,
    SCHEMA_USER_VERSION,
    RunStoreError,
    _DDL,
    _MIGRATION_V2_DDL,
    MUTATION_TIERS,
    _V4_META,
    _V4_TABLES,
    _SYNC_FOLDER_MARKERS,
    _check_storage_path,
    sha256_file,
    utc_now,
)
from ._transactions import _TransactionsMixin, transaction_outcome
from ._usage import _UsageMixin


def _validate_host_tier(host_fingerprint: str, mutation_tier: str) -> None:
    if mutation_tier not in MUTATION_TIERS:
        raise RunStoreError("invalid_mutation_tier")
    if not isinstance(host_fingerprint, str) or not re.fullmatch("[0-9a-f]{64}", host_fingerprint):
        raise RunStoreError("invalid_host_fingerprint")


def _evidence_json(value: dict | list) -> str:
    if not isinstance(value, (dict, list)):
        raise RunStoreError("invalid_evidence_json")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


class RunStore(_GrantsMixin, _TransactionsMixin, _UsageMixin, _ProjectionsMixin):
    """SQLite-backed single write authority for one simulation run directory."""

    def __init__(self, run_dir: str | Path) -> None:
        raw_path = Path(run_dir)
        self._desired_journal, self._journal_warning = _check_storage_path(raw_path)
        if _is_reparse_or_symlink(raw_path):
            raise RunStoreError('unsafe_ledger_path')
        self.run_dir = raw_path.resolve()
        self.evidence_dir = self.run_dir / ".evidence"
        self.db_path = self.evidence_dir / "state.db"
        self._reader: sqlite3.Connection | None = None
        self.execution_meter = None

    def _check_ledger_path(self):
        # Resolve again at the connection boundary: a previously safe directory may have been replaced.
        if any(_is_reparse_or_symlink(path) for path in (self.run_dir, self.evidence_dir, self.db_path)):
            raise RunStoreError('unsafe_ledger_path')

    @contextmanager
    def read_snapshot(self) -> Iterator["RunStore"]:
        """Pin one read transaction; detach facts before replaying large files."""
        if self._reader is not None:
            yield self
            return
        self._check_ledger_path()
        if not self.db_path.is_file():
            raise RunStoreError(f"RunStore database not initialized: {self.db_path}")
        uri = self.db_path.as_uri() + "?mode=ro"

        def open_snapshot(source: str) -> sqlite3.Connection:
            conn = sqlite3.connect(source, uri=True, isolation_level=None)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("BEGIN")
                conn.execute("SELECT run_id FROM run_meta WHERE id=1").fetchone()
                return conn
            except BaseException:
                conn.close()
                raise

        try:
            conn = open_snapshot(uri)
        except sqlite3.OperationalError:
            # SQLite may need to create shared memory even for a read-only WAL
            # connection. An immutable reader cannot replay outstanding changes.
            for suffix in ("-wal", "-journal"):
                sidecar = self.db_path.with_name(self.db_path.name + suffix)
                try:
                    size = sidecar.lstat().st_size
                except FileNotFoundError:
                    continue
                if size or _is_reparse_or_symlink(sidecar):
                    raise
            self._check_ledger_path()
            conn = open_snapshot(uri + "&immutable=1")
        with closing(conn):
            yield self._read_view(conn)

    def _read_view(self, conn):
        view = RunStore(self.run_dir)
        view._reader = conn
        return view

    @staticmethod
    def _ensure_schema_upgraded(conn: sqlite3.Connection) -> None:
        row = conn.execute("PRAGMA user_version").fetchone()
        ver = int(row[0]) if row is not None else 0
        if ver < 2:
            # executescript would implicitly commit the migration before the first write.
            for statement in _MIGRATION_V2_DDL.split(";"):
                if statement.strip():
                    conn.execute(statement)
        if ver < 3:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(grants)").fetchall()}
            if "approval_method" not in cols:
                conn.execute("ALTER TABLE grants ADD COLUMN approval_method TEXT")
        if ver < 4:
            columns = {r[1] for r in conn.execute("PRAGMA table_info(run_meta)")}
            for name, kind in _V4_META.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE run_meta ADD COLUMN {name} {kind}")
            for statement in _V4_TABLES:
                conn.execute(statement)
        if ver < SCHEMA_USER_VERSION:
            conn.execute(f"PRAGMA user_version = {SCHEMA_USER_VERSION}")

    @staticmethod
    def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            (table_name,),
        ).fetchone()
        return row is not None

    @contextmanager
    def _connect(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        if self._reader is not None:
            if write:
                raise RunStoreError("read_only_snapshot")
            yield self._reader
            return
        self._check_ledger_path()
        if not self.db_path.is_file():
            raise RunStoreError(f"RunStore database not initialized: {self.db_path}")
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA foreign_keys = ON")
            if write:
                conn.execute("BEGIN IMMEDIATE")
                self._ensure_schema_upgraded(conn)
            yield conn
            if write:
                conn.execute("COMMIT")
        except BaseException:
            if write and conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def init_run(
        self,
        *,
        decision: str,
        run_id: str | None = None,
        parent_run_id: str | None = None,
        parent_checkpoint_sha256: str | None = None,
        spec_sha256: str | None = None,
        snapshot_file_sha256: str | None = None,
        lineage: dict | None = None,
    ) -> dict[str, Any]:
        self._check_ledger_path()
        if self.db_path.exists():
            raise RunStoreError(f"Run already initialized: {self.run_dir}")
        require_enrollment(self, lineage)

        for rel in (
            "input",
            "setup/geometry",
            "setup/mesh",
            "setup/physics",
            "solve/final",
            "solve/checkpoints",
            "solve/logs",
            "result/metrics",
            "result/figures/single",
            "result/figures/composite",
            "result/figures/assets",
            "result/figures/qa",
            "result/tables",
            ".evidence/receipts",
            ".evidence/reviews",
        ):
            (self.run_dir / rel).mkdir(parents=True, exist_ok=True)

        now = utc_now()
        rid = run_id or self.run_dir.name
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute(f"PRAGMA journal_mode = {self._desired_journal}")
            conn.execute("PRAGMA synchronous = FULL")
            conn.executescript("BEGIN IMMEDIATE;\n" + _DDL)
            conn.execute(f"PRAGMA user_version = {SCHEMA_USER_VERSION}")
            conn.execute(
                """
                INSERT INTO run_meta (
                    id, run_id, decision, phase, status, created_utc, updated_utc,
                    parent_run_id, parent_checkpoint_sha256, spec_sha256,
                    journal_mode, journal_warning, projection_dirty
                ) VALUES (1, ?, ?, 'frame', 'initialized', ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    rid,
                    decision,
                    now,
                    now,
                    parent_run_id,
                    parent_checkpoint_sha256,
                    spec_sha256,
                    self._desired_journal,
                    self._journal_warning,
                ),
            )
            for gid in ("environment", "inputs", "solve_integrity", "delivery"):
                conn.execute(
                    "INSERT INTO gates (gate_id, verdict, reason, updated_utc) VALUES (?, ?, ?, ?)",
                    (gid, Verdict.UNKNOWN.value, "initialized; evidence not yet collected", now),
                )
            spec_snap = self.run_dir / "input" / "spec-snapshot.json"
            if snapshot_file_sha256 is not None:
                if not spec_sha256 or not spec_snap.is_file() or sha256_file(spec_snap) != snapshot_file_sha256:
                    raise RunStoreError("Snapshot changed during run initialization")
                snap_file_hash = snapshot_file_sha256
                conn.execute(
                    """
                    INSERT INTO run_kv (key, value_json, updated_utc)
                    VALUES ('spec_snapshot_sha256', ?, ?)
                    ON CONFLICT(key) DO UPDATE SET
                        value_json = excluded.value_json,
                        updated_utc = excluded.updated_utc
                    """,
                    (json.dumps(snap_file_hash), now),
                )
            detail = {"decision": decision, "journal_mode": self._desired_journal}
            if lineage is not None:
                if lineage["run_id"] != rid or lineage["snapshot_sha256"] != snapshot_file_sha256:
                    raise RunStoreError("task_identity_conflict")
                put(conn, "task_lineage", lineage)
                if lineage['parent_run_id'] is None:
                    put(conn, 'task_usage_head', lineage['task_id'])
                    put(conn, 'task_members_sha256', canonical_digest({}))
                detail["lineage_sha256"] = canonical_digest(lineage)
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'init_run', '.evidence/state.db', 0, 'ok', ?)
                """,
                (now, json.dumps(detail)),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        self._project_committed()
        return self.get_run_meta()

    def task_identity(self) -> dict | None:
        return resolve_task(self)[1]

    def _project_committed(self) -> str | None:
        """Projection failure is not business failure. The dirty version can be re-exported."""
        try:
            return None if self.export_projections(include_index=False) else 'projection_superseded'
        except (OSError, sqlite3.Error, ValueError, RunStoreError) as exc:
            return type(exc).__name__

    def get_run_meta(self, *, flush_projections: bool = False) -> dict[str, Any]:
        with self._connect(write=False) as conn:
            row = conn.execute("SELECT * FROM run_meta WHERE id = 1").fetchone()
            if row is None:
                raise RunStoreError("task_identity_unavailable")
            data = dict(row)
        if self._reader is None and flush_projections and data.get("projection_dirty"):
            self.export_projections()
            return self.get_run_meta()
        return data

    def set_v4_metadata(self, *, ir_schema_version: int, mutation_tier: str, host_fingerprint: str) -> dict:
        _validate_host_tier(host_fingerprint, mutation_tier)
        if type(ir_schema_version) is not int or ir_schema_version != 4:
            raise RunStoreError("invalid_ir_schema_version")
        with self._connect(write=True) as conn:
            old = self._read_view(conn).get_run_meta()
            prior = old["mutation_tier"]
            if prior is not None and MUTATION_TIERS.index(prior) > MUTATION_TIERS.index(mutation_tier):
                raise RunStoreError("mutation_tier_downgrade")
            if old["host_fingerprint"] not in (None, host_fingerprint):
                raise RunStoreError("host_fingerprint_mismatch")
            conn.execute(
                """UPDATE run_meta SET ir_schema_version=?, mutation_tier=?, host_fingerprint=?,
                   updated_utc=?, projection_dirty=1 WHERE id=1""",
                (ir_schema_version, mutation_tier, host_fingerprint, utc_now()),
            )
        self._project_committed()
        return self.get_run_meta()

    def record_micro_qualification(self, *, qual_id: str, host_fingerprint: str, cache_key: str,
                                   topology_template: str, mutation_tier: str, status: str,
                                   receipt: dict, verified_utc: str | None = None) -> dict:
        _validate_host_tier(host_fingerprint, mutation_tier)
        raw = _evidence_json(receipt)
        digest = hashlib.sha256(raw.encode()).hexdigest()
        with self._connect(write=True) as conn:
            conn.execute(
                """INSERT INTO micro_qualifications
                   (qual_id, host_fingerprint, cache_key, topology_template, mutation_tier, status,
                    receipt_sha256, receipt_json, verified_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (qual_id, host_fingerprint, cache_key, topology_template, mutation_tier, status,
                 digest, raw, verified_utc or utc_now()),
            )
            return dict(conn.execute("SELECT * FROM micro_qualifications WHERE qual_id=?", (qual_id,)).fetchone())

    def list_micro_qualifications(self, *, host_fingerprint: str | None = None) -> list[dict]:
        with self._connect() as conn:
            if not self._table_exists(conn, "micro_qualifications"):
                return []
            rows = conn.execute(
                """SELECT * FROM micro_qualifications WHERE ? IS NULL OR host_fingerprint=?
                   ORDER BY verified_utc, qual_id""", (host_fingerprint, host_fingerprint),
            )
            return [dict(row) for row in rows]

    def upsert_study_node(self, *, node_id: str, study_id: str, run_id: str, ir_patch: dict | list,
                          warmstart_mode: str, warmstart_audit: dict, status: str,
                          parent_node_id: str | None = None) -> dict:
        """A node's identity and patch are immutable. Only progress and its audit may change."""
        patch = _evidence_json(ir_patch)
        digest = hashlib.sha256(patch.encode()).hexdigest()
        now = utc_now()
        with self._connect(write=True) as conn:
            cursor = conn.execute(
                """INSERT INTO study_nodes
                   (node_id, study_id, parent_node_id, run_id, ir_patch_json, ir_patch_sha256,
                    warmstart_mode, warmstart_audit_json, status, created_utc, updated_utc)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(node_id) DO UPDATE SET
                     warmstart_mode=excluded.warmstart_mode, warmstart_audit_json=excluded.warmstart_audit_json,
                     status=excluded.status, updated_utc=excluded.updated_utc
                   WHERE study_id=excluded.study_id AND run_id=excluded.run_id
                     AND parent_node_id IS excluded.parent_node_id AND ir_patch_sha256=excluded.ir_patch_sha256""",
                (node_id, study_id, parent_node_id, run_id, patch, digest, warmstart_mode,
                 _evidence_json(warmstart_audit), status, now, now),
            )
            if cursor.rowcount != 1:
                raise RunStoreError("study_node_lineage_conflict")
            return dict(conn.execute("SELECT * FROM study_nodes WHERE node_id=?", (node_id,)).fetchone())

    def list_study_nodes(self, *, study_id: str | None = None) -> list[dict]:
        with self._connect() as conn:
            if not self._table_exists(conn, "study_nodes"):
                return []
            rows = conn.execute(
                "SELECT * FROM study_nodes WHERE ? IS NULL OR study_id=? ORDER BY created_utc, node_id",
                (study_id, study_id),
            )
            return [dict(row) for row in rows]

    def append_event(
        self,
        *,
        phase: str,
        action: str,
        target: str,
        mutating: bool,
        status: str,
        detail: dict[str, Any] | None = None,
    ) -> int:
        now = utc_now()
        if phase in {'execution', 'publication'}:
            raise RunStoreError('protected_task_fact')
        with self._connect(write=True) as conn:
            cur = conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (now, phase, action, target, int(mutating), status, json.dumps(detail or {}, ensure_ascii=False)),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            seq = int(cur.lastrowid or 0)
        self._project_committed()
        return seq

    def native_check_usage(self, *, task: bool = False) -> dict[str, Any]:
        """Local wrapper measurements, or the input family's debit for stage admission."""
        total = dict(checks=0, wall_seconds=0., core_seconds=0.)
        family = []
        bounds = {}
        if task and self.run_dir.parent.name == "runs":
            def has_checks(conn):
                return conn.execute("SELECT 1 FROM events WHERE action='native_check' LIMIT 1").fetchone()

            anchor = self.verify_spec_snapshot_integrity()
            if not anchor["ok"]:
                raise RunStoreError("task_identity_unavailable")
            root, binding = resolve_task(self, _family_ledgers=family)
            if binding:
                bounds = {key: item for key, item in root._external_attempts(binding).items()
                          if 'bound_version' in item and item['operation'] in ('doctor', 'mesh-check', 'reopen-check')}
            family.extend(self._matching_task_ledgers(anchor, has_checks))

        for ledger in (self, *family):
            # A crash may also have lost the native_check projection of the
            # wrapper. Count the root debit once, with or without that event.
            local = {}
            if bounds:
                member = (ledger.get_kv('task_lineage') or {}).get('member_id')
                local = {key: row for key, row in bounds.items() if row['member_id'] == member}
            ledger._sum_native_checks(total, local)
        return total

    def _sum_native_checks(self, total, bounds):
        seen = set()
        with self._connect() as conn:
            for row in conn.execute("SELECT detail_json FROM events WHERE action='native_check'"):
                usage = json.loads(row[0])
                if usage.get("charged") is False:
                    continue
                if usage.get("charged") is not True:
                    raise RunStoreError("invalid_native_usage")
                for key in ("wall_seconds", "core_seconds"):
                    value = usage.get(key)
                    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                        raise RunStoreError("invalid_native_usage")
                key = usage.get('attempt_id')
                if key in bounds:
                    item = bounds[key]
                    if (key in seen or usage['wall_seconds'] != item.get('execution_seconds')
                            or usage['core_seconds'] != item.get('core_seconds')
                            or usage.get('requested_cores') != item['cores']
                            or any(usage.get(k) != item[k] for k in ('operation', 'snapshot_sha256', 'run_id', 'task_id'))):
                        raise RunStoreError('invalid_native_usage')
                    seen.add(key)
                    continue
                total['wall_seconds'] += usage['wall_seconds']
                total['core_seconds'] += usage['core_seconds']
                total["checks"] += 1
        for item in bounds.values():
            total['checks'] += 1
            total['wall_seconds'] += item['upper_bound_seconds']
            total['core_seconds'] += item['upper_bound_seconds'] * item['cores']
            total['accounting'] = 'upper_bound'

    def memory_history(self) -> list[dict[str, Any]]:
        """Return durable receipts, never read projections or mutate a session on lookup."""
        with self._connect() as conn:
            rows = conn.execute("""
                SELECT seq,utc,action,status,detail_json FROM events
                WHERE action IN ('set_workflow_phase','memory_recommend','memory_decision',
                                 'memory_candidate','memory_incident','memory_recovery')
                   OR (action='sample' AND json_extract(detail_json,'$.diagnostic_memory.onset')=1)
                ORDER BY seq
            """).fetchall()
        result = []
        for row in rows:
            detail = json.loads(row["detail_json"])
            action = row["action"]
            if action == "sample":
                detail = dict(detail["diagnostic_memory"], tx_id=detail["tx_id"])
                result.append(dict(seq=row["seq"], utc=row["utc"], action="memory_incident",
                                   status=detail["status"], detail=detail))
                continue
            if action == "set_workflow_phase":
                if not detail.get("memory"):
                    continue
                action, detail = "memory_recommend", detail["memory"]
            status = detail["status"] if action == "memory_recommend" else row["status"]
            result.append(dict(seq=row["seq"], utc=row["utc"], action=action, status=status, detail=detail))
        return result

    def record_memory_decisions(self, decisions: list[dict[str, str]]) -> None:
        """Append changed declarations only, atomically, so a repeated report is idempotent."""
        with self._connect(write=True) as conn:
            if conn.execute("SELECT 1 FROM transactions WHERE status IN ('pending','unknown-interrupted')").fetchone():
                raise RunStoreError("Unresolved transaction blocks memory declarations")
            for item in decisions:
                target = item["stage"] + "/" + item["card_id"]
                previous = conn.execute(
                    "SELECT detail_json FROM events WHERE action='memory_decision' AND target=? ORDER BY seq DESC LIMIT 1",
                    (target,)).fetchone()
                if previous and json.loads(previous[0]) == item:
                    continue
                now = utc_now()
                conn.execute("""
                    INSERT INTO events (utc,phase,action,target,mutating,status,detail_json)
                    VALUES (?, 'deliver', 'memory_decision', ?, 1, ?, ?)
                """, (now, target, item["decision"], json.dumps(item, ensure_ascii=False)))
                conn.execute("UPDATE run_meta SET updated_utc=?,projection_dirty=1 WHERE id=1", (now,))
        self._project_committed()

    def set_session_layer(self, session_id: str, layer: str, *, memory: dict | None = None) -> dict[str, Any]:
        now = utc_now()
        with self._connect(write=True) as conn:
            meta = conn.execute("SELECT run_id FROM run_meta WHERE id = 1").fetchone()
            assert meta is not None
            run_id = str(meta["run_id"])
            conn.execute(
                """
                INSERT INTO session_layers (session_id, run_id, active_layer, updated_utc)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(session_id, run_id)
                DO UPDATE SET active_layer = excluded.active_layer, updated_utc = excluded.updated_utc
                """,
                (session_id, run_id, layer, now),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, ?, 'set_workflow_phase', 'session_layers', 0, 'ok', ?)
                """,
                (now, layer, json.dumps({"session_id": session_id, "active_layer": layer,
                                         **({"memory": memory} if memory else {})})),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self._project_committed()
        return {"session_id": session_id, "run_id": run_id, "active_layer": layer, "updated_utc": now}

    def get_session_layer(self, session_id: str) -> str:
        with self._connect(write=False) as conn:
            meta = conn.execute("SELECT run_id FROM run_meta WHERE id = 1").fetchone()
            assert meta is not None
            row = conn.execute(
                "SELECT active_layer FROM session_layers WHERE session_id = ? AND run_id = ?",
                (session_id, str(meta["run_id"])),
            ).fetchone()
            return str(row["active_layer"]) if row is not None else "env"

    def _describe_artifact(self, *, path: Path, role: str, producer: str) -> dict[str, Any]:
        from ._publish_files import describe, destination
        raw = path.absolute()
        rel = raw.relative_to(self.run_dir).as_posix()
        if (rel.split('/')[0].casefold() in {'.evidence', 'inputs'} or
                rel.casefold() in {'run.json', 'readme.md', 'manifest.json', 'input/spec-snapshot.json'}):
            raise RunStoreError('protected_artifact_path')
        return describe(destination(self.run_dir, rel), rel, role, producer)[0]

    @staticmethod
    def _record_artifact(conn, artifact: dict[str, Any], now: str) -> None:
        rel, role, producer = artifact["rel_path"], artifact["role"], artifact["producer"]
        digest, size = artifact["sha256"], artifact["size_bytes"]
        alias = conn.execute('SELECT rel_path FROM artifacts WHERE rel_path=? COLLATE NOCASE', (rel,)).fetchone()
        if alias and alias[0] != rel:
            raise RunStoreError('artifact_path_conflict')
        if rel.startswith('solve/checkpoints/'):
            from ..tx.segments import require_retained_file
            require_retained_file(conn, rel)
        if role in FINAL_SOLUTION_FILES or rel.casefold().startswith("solve/final/"):
            if producer == "cfd_transaction" and FINAL_SOLUTION_FILES.get(role) != rel:
                raise RunStoreError("protected_final_path")
            prior = conn.execute("""
                SELECT * FROM artifacts WHERE rel_path=? COLLATE NOCASE
                OR (role=? AND role IN ('final_case','final_data','reload_receipt'))
            """, (rel, role)).fetchall()
            if prior:
                if len(prior) == 1 and not prior[0]["pruned"] and all(prior[0][k] == v for k, v in artifact.items()):
                    return
                raise RunStoreError("protected_final_artifact")
        conn.execute(
            """
            INSERT INTO artifacts (rel_path, role, sha256, size_bytes, producer, pruned, registered_utc)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(rel_path) DO UPDATE SET
                role = excluded.role,
                sha256 = excluded.sha256,
                size_bytes = excluded.size_bytes,
                producer = excluded.producer,
                pruned = 0,
                registered_utc = excluded.registered_utc
            """,
            (rel, role, digest, size, producer, now),
        )
        conn.execute(
            """
            INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
            VALUES (?, 'deliver', 'register_artifact', ?, 1, 'ok', ?)
            """,
            (now, rel, json.dumps({"role": role, "sha256": digest, "size_bytes": size, "producer": producer})),
        )

    def register_artifact(self, *, path: Path, role: str, producer: str) -> dict[str, Any]:
        artifact = self._describe_artifact(path=path, role=role, producer=producer)
        now = utc_now()
        with self._connect(write=True) as conn:
            if (role in FINAL_SOLUTION_FILES or artifact["rel_path"].casefold().startswith("solve/final/")) and conn.execute(
                "SELECT 1 FROM transactions WHERE layer='solve' UNION ALL SELECT 1 FROM run_kv WHERE key='solve_job' LIMIT 1"
            ).fetchone():
                raise RunStoreError("protected_final_artifact")
            if conn.execute("SELECT 1 FROM run_kv WHERE key='artifact_pending'").fetchone():
                raise RunStoreError('publication_pending')
            if conn.execute("SELECT 1 FROM run_kv g, json_each(g.value_json, '$.files') f "
                            "WHERE g.key GLOB 'artifact_group:*' AND json_extract(f.value,'$.rel_path')=?",
                            (artifact['rel_path'],)).fetchone():
                raise RunStoreError('protected_artifact_identity')
            self._record_artifact(conn, artifact, now)
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self._project_committed()
        return artifact

    def list_artifacts(self) -> list[dict[str, Any]]:
        with self._connect(write=False) as conn:
            rows = conn.execute("SELECT * FROM artifacts ORDER BY artifact_id ASC").fetchall()
            return [dict(r) for r in rows]

    def list_gates(self) -> list[dict[str, Any]]:
        with self._connect(write=False) as conn:
            rows = conn.execute("SELECT * FROM gates ORDER BY gate_id ASC").fetchall()
            return [dict(r) for r in rows]

    def set_gate(
        self,
        *,
        gate_id: str,
        verdict: Verdict,
        reason: str,
        allow_physical_pass: bool = True,
        approver: str | None = None,
        approval_method: str | None = None,
        current_profile: dict | None = None,
    ) -> dict[str, Any]:
        """Publish an evidence-checked gate verdict bound to the current run basis."""
        from ..post.assessment import assess_facts
        from ..post.facts import read_assessment_facts
        from ..post.gates import GATE_IDS, environment_gate

        if gate_id not in GATE_IDS:
            raise RunStoreError("unknown_evidence_gate")
        if self.is_read_only():
            raise RunStoreError("read_only_locked")
        is_decision = verdict in (Verdict.PASS, Verdict.FAIL_ACCEPTED)
        if is_decision and not allow_physical_pass:
            raise RunStoreError("physical_pass_not_allowed")
        clean_approver = (
            approver.strip() if approver and approver.strip()
            else ("autonomous-agent" if is_decision else None)
        )
        clean_method = approval_method.strip() if approval_method and approval_method.strip() else "autonomous"
        facts = read_assessment_facts(self, depth="full", include_history=True)
        if facts.has_unresolved_transactions():
            raise RunStoreError("writes_frozen_interrupted")
        if is_decision or verdict == Verdict.EVIDENCE_COMPLETE:
            if not facts.anchor["ok"]:
                raise RunStoreError(facts.anchor["error_code"])
        signoff = None
        if is_decision:
            if not reason.strip():
                raise RunStoreError("gate_reason_required")
            review = assess_facts(facts, scope="full", purpose="signoff")
            if verdict == Verdict.PASS:
                if not review["physical_signoff"]["eligible"]:
                    raise RunStoreError("signoff_ineligible:" + ",".join(review["physical_signoff"]["reason_codes"]))
                if current_profile is not None and environment_gate(
                    facts, review["transaction_integrity"]["terminal_tx_id"], current_profile
                )["finding"] != "met":
                    raise RunStoreError("live_profile_changed")
            signoff = dict(version=1, scope="full", run_id=facts.meta["run_id"], basis=review["basis"]["signoff"])
        elif verdict == Verdict.EVIDENCE_COMPLETE and facts.anchor.get("anchored"):
            review = assess_facts(facts, scope="full", purpose="gate")
            if review["validity"] == "stale":
                raise RunStoreError("basis_changed")
            if (
                not review["transaction_integrity"]["terminal_tx_id"]
                or review["gates"]["inputs"]["finding"] != "met"
                or review["gates"][gate_id]["finding"] != "met"
            ):
                raise RunStoreError("insufficient_evidence")
            if gate_id == "environment":
                if not current_profile or environment_gate(
                    facts, review["transaction_integrity"]["terminal_tx_id"], current_profile
                )["finding"] != "met":
                    raise RunStoreError("live_profile_changed")
        now = utc_now()
        with self._connect(write=True) as conn:
            if facts.recheck(self._read_view(conn)):
                raise RunStoreError("basis_changed")
            old = next((g for g in facts.gates if g["gate_id"] == gate_id), None)
            if not old:
                raise RunStoreError("missing_gate_record")
            conn.execute(
                "UPDATE gates SET verdict=?, reason=?, approver=?, approval_method=?, updated_utc=? WHERE gate_id=?",
                (verdict.value, reason, clean_approver, clean_method, now, gate_id),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'decide', 'set_gate', ?, 1, 'ok', ?)
                """,
                (
                    now,
                    gate_id,
                    json.dumps(
                        {
                            "verdict": verdict.value,
                            "reason": reason,
                            "approver": clean_approver,
                            "approval_method": clean_method,
                            **({"signoff": signoff} if signoff else {}),
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self._project_committed()
        return {
            "gate_id": gate_id,
            "verdict": verdict.value,
            "reason": reason,
            "approver": clean_approver,
            "approval_method": clean_method,
            "updated_utc": now,
        }

    def list_transactions(self) -> list[dict[str, Any]]:
        with self._connect(write=False) as conn:
            rows = conn.execute("SELECT * FROM transactions ORDER BY rowid ASC").fetchall()
            return [dict(r, outcome=transaction_outcome(r)) for r in rows]

    def get_recovery_state(self) -> dict[str, Any] | None:
        """Return persisted RecoveryStateMachine snapshot or None if untouched."""
        with self._connect(write=False) as conn:
            if not self._table_exists(conn, "recovery_state"):
                return None
            row = conn.execute("SELECT * FROM recovery_state WHERE id = 1").fetchone()
            if row is None:
                return None
            ext: dict[str, Any] = {}
            if self._table_exists(conn, "run_kv"):
                ext_row = conn.execute("SELECT value_json FROM run_kv WHERE key = 'recovery_state_ext'").fetchone()
                if ext_row is not None:
                    try:
                        parsed_ext = json.loads(ext_row["value_json"])
                        if isinstance(parsed_ext, dict):
                            ext = parsed_ext
                    except ValueError:
                        ext = {}
            return {
                "config": {
                    "max_attempts": int(row["max_attempts"]),
                    "max_consecutive_worsening": int(row["max_consecutive_worsening"]),
                    "worsening_factor": float(row["worsening_factor"]),
                },
                "attempts": int(row["attempts"]),
                "consecutive_worsening": int(row["consecutive_worsening"]),
                "best_residual": float(row["best_residual"]) if row["best_residual"] is not None else None,
                "best_residuals": dict(ext.get("best_residuals") or {}),
                "best_checkpoint_ref": ext.get("best_checkpoint_ref"),
                "halted": bool(row["halted"]),
                "halt_reason": row["halt_reason"],
                "history": json.loads(row["history_json"]),
                "updated_utc": row["updated_utc"],
            }

    def save_recovery_state(self, state: dict[str, Any]) -> dict[str, Any]:
        """Persist RecoveryStateMachine state atomically into state.db."""
        now = utc_now()
        cfg = state.get("config") or {}
        attempts = int(state.get("attempts", 0))
        consecutive = int(state.get("consecutive_worsening", 0))
        best = float(state["best_residual"]) if state.get("best_residual") is not None else None
        halted = 1 if state.get("halted") else 0
        halt_reason = str(state["halt_reason"]) if state.get("halt_reason") is not None else None
        max_attempts = int(cfg.get("max_attempts", 3))
        max_worsening = int(cfg.get("max_consecutive_worsening", 1))
        worsening_factor = float(cfg.get("worsening_factor", 1.05))
        history_json = json.dumps(state.get("history") or [], ensure_ascii=False)
        ext_payload = json.dumps(
            {
                "best_residuals": dict(state.get("best_residuals") or {}),
                "best_checkpoint_ref": state.get("best_checkpoint_ref"),
            },
            ensure_ascii=False,
        )
        with self._connect(write=True) as conn:
            if state.get('best_checkpoint_ref'):
                from ..tx.segments import require_retained_checkpoint
                require_retained_checkpoint(conn, state['best_checkpoint_ref'])
            if self._table_exists(conn, "run_kv"):
                conn.execute(
                    """
                    INSERT INTO run_kv (key, value_json, updated_utc) VALUES ('recovery_state_ext', ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_utc = excluded.updated_utc
                    """,
                    (ext_payload, now),
                )
            conn.execute(
                """
                INSERT INTO recovery_state (
                    id, attempts, consecutive_worsening, best_residual, halted, halt_reason,
                    max_attempts, max_consecutive_worsening, worsening_factor, history_json, updated_utc
                ) VALUES (1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    attempts = excluded.attempts,
                    consecutive_worsening = excluded.consecutive_worsening,
                    best_residual = excluded.best_residual,
                    halted = excluded.halted,
                    halt_reason = excluded.halt_reason,
                    max_attempts = excluded.max_attempts,
                    max_consecutive_worsening = excluded.max_consecutive_worsening,
                    worsening_factor = excluded.worsening_factor,
                    history_json = excluded.history_json,
                    updated_utc = excluded.updated_utc
                """,
                (
                    attempts,
                    consecutive,
                    best,
                    halted,
                    halt_reason,
                    max_attempts,
                    max_worsening,
                    worsening_factor,
                    history_json,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'solve', 'recovery_execute', 'recovery_state', 1, ?, ?)
                """,
                (
                    now,
                    "halted" if halted else "ok",
                    json.dumps(
                        {
                            "attempts": attempts,
                            "halted": bool(halted),
                            "halt_reason": halt_reason,
                            "best_residual": best,
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self._project_committed()
        return self.get_recovery_state() or {}

    def reset_recovery_state(self, *, operator: str, reason: str = "manual_reset") -> dict[str, Any]:
        """Reset persisted recovery state with audit trail."""
        if not operator or not operator.strip():
            raise RunStoreError("operator must be a non-empty identifier")
        now = utc_now()
        with self._connect(write=True) as conn:
            conn.execute("DELETE FROM recovery_state WHERE id = 1")
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'solve', 'reset_recovery_state', 'recovery_state', 1, 'ok', ?)
                """,
                (now, json.dumps({"operator": operator.strip(), "reason": reason}, ensure_ascii=False)),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self._project_committed()
        return {"status": "reset", "operator": operator.strip(), "reason": reason, "updated_utc": now}

    def reserve_feedback(self, definition_sha256: str) -> None:
        """At most one immutable continuation allocation per original study, even across processes."""
        payload = json.dumps(definition_sha256)
        with self._connect(write=True) as conn:
            conn.execute("INSERT OR IGNORE INTO run_kv VALUES ('feedback_allocation',?,?)", (payload, utc_now()))
            row = conn.execute("SELECT value_json FROM run_kv WHERE key='feedback_allocation'").fetchone()
            if row[0] != payload:
                raise RunStoreError('feedback budget already allocated')

    def set_kv(self, key: str, value: Any) -> dict[str, Any]:
        """Persist a JSON-serializable runtime metadata entry in state.db."""
        clean_key = key.strip()
        if not clean_key:
            raise RunStoreError("kv key must be non-empty")
        if clean_key.startswith(('task_', 'artifact_', 'projection_')) or clean_key in {
                'solve_job', 'spec_snapshot_sha256', 'recovery_state_ext', 'boundary_areas', 'feedback_allocation',
                'study', 'regional_study', 'study_batch_approval'}:
            raise RunStoreError('protected_task_fact')
        return self._write_metadata(clean_key, value)

    def bind_study(self, definition, *, regional=False):
        if not isinstance(definition, dict) or not definition:
            raise RunStoreError('invalid_study_definition')
        self._write_metadata('regional_study' if regional else 'study', definition, immutable=True)

    def _write_metadata(self, key, value, *, immutable=False):
        with self._connect(write=True) as conn:
            if immutable:
                previous = self._read_view(conn).get_kv(key)
                if previous is not None:
                    if previous != value:
                        raise RunStoreError('study_definition_changed')
                    return
            now = utc_now()
            put(conn, key, value)
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self._project_committed()
        return {"key": key, "value": value, "updated_utc": now}

    def get_kv(self, key: str, default: Any = None) -> Any:
        """Read a persisted runtime metadata entry from state.db."""
        with self._connect(write=False) as conn:
            if not self._table_exists(conn, "run_kv"):
                return default
            row = conn.execute("SELECT value_json FROM run_kv WHERE key = ?", (key.strip(),)).fetchone()
            if row is None:
                return default
            return json.loads(row["value_json"])

    def set_boundary_areas(self, boundary_areas: dict[str, float]) -> dict[str, float]:
        """Cache validated positive boundary areas (m^2) in state.db."""
        clean: dict[str, float] = {}
        for k, v in boundary_areas.items():
            val = float(v)
            if not math.isfinite(val) or val <= 0.0:
                raise RunStoreError(f"Boundary area for {k!r} must be positive, got {v!r}")
            clean[str(k)] = val
        with self._connect(write=True) as conn:
            # A v1 migration can initialize a missing cache, but never replace a selected mesh binding.
            if conn.execute("SELECT 1 FROM run_kv WHERE key='boundary_areas' UNION ALL "
                            "SELECT 1 FROM transactions WHERE layer='mesh' AND status='committed' AND "
                            "(json_type(request_json,'$.patch.build_mesh') IS NOT NULL OR "
                            " json_type(readback_json,'$.mesh_rel_path') IS NOT NULL)").fetchone():
                raise RunStoreError('protected_mesh_binding')
            put(conn, 'boundary_areas', clean)
        return clean

    def get_boundary_areas(self) -> dict[str, float] | None:
        """Return cached boundary areas (m^2) or None."""
        raw = self.get_kv("boundary_areas")
        if not isinstance(raw, dict) or not raw:
            return None
        return {str(k): float(v) for k, v in raw.items()}

    def anchor_spec_snapshot(self, *, spec_sha256: str, snapshot_file_sha256: str) -> dict[str, Any]:
        """Anchor frozen spec and snapshot file hashes into state.db."""
        now = utc_now()
        with self._connect(write=True) as conn:
            old = self._read_view(conn).get_kv('spec_snapshot_sha256')
            if old and (old != snapshot_file_sha256 or self._read_view(conn).get_run_meta()['spec_sha256'] != spec_sha256):
                raise RunStoreError('protected_spec_snapshot')
            conn.execute(
                "UPDATE run_meta SET spec_sha256 = ?, updated_utc = ?, projection_dirty = 1 WHERE id = 1",
                (spec_sha256, now),
            )
            conn.execute(
                """
                INSERT INTO run_kv (key, value_json, updated_utc)
                VALUES ('spec_snapshot_sha256', ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_utc = excluded.updated_utc
                """,
                (json.dumps(snapshot_file_sha256), now),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'anchor_spec_snapshot', 'input/spec-snapshot.json', 1, 'ok', ?)
                """,
                (
                    now,
                    json.dumps(
                        {
                            "spec_sha256": spec_sha256,
                            "snapshot_file_sha256": snapshot_file_sha256,
                        }
                    ),
                ),
            )
        self._project_committed()
        return {
            "spec_sha256": spec_sha256,
            "snapshot_file_sha256": snapshot_file_sha256,
            "updated_utc": now,
        }

    def verify_spec_snapshot_integrity(self) -> dict[str, Any]:
        """Fail-closed verification of input/spec-snapshot.json against state.db anchors."""
        meta = self.get_run_meta(flush_projections=False)
        expected_spec_sha = meta.get("spec_sha256")
        expected_snap_sha = self.get_kv("spec_snapshot_sha256")
        anchored = bool(expected_spec_sha or expected_snap_sha)
        snap_path = self.run_dir / "input" / "spec-snapshot.json"

        if not snap_path.is_file():
            if anchored:
                return {
                    "ok": False,
                    "anchored": True,
                    "error_code": "spec_snapshot_missing",
                    "reason": "Anchored spec-snapshot.json is missing from run_dir/input/.",
                    "expected_spec_sha256": expected_spec_sha,
                    "expected_snapshot_sha256": expected_snap_sha,
                    "spec": None,
                }
            return {"ok": True, "anchored": False, "spec": None}

        try:
            content = snap_path.read_bytes()
        except OSError as exc:
            return {"ok": False, "anchored": anchored, "error_code": "spec_snapshot_invalid",
                    "reason": f"Failed to read spec-snapshot.json: {exc}", "spec": None}
        actual_snap_sha = hashlib.sha256(content).hexdigest()
        if expected_snap_sha and actual_snap_sha != expected_snap_sha:
            return {
                "ok": False,
                "anchored": True,
                "error_code": "spec_snapshot_tampered",
                "reason": "spec-snapshot.json file hash does not match state.db anchor.",
                "expected_snapshot_sha256": expected_snap_sha,
                "actual_snapshot_sha256": actual_snap_sha,
                "spec": None,
            }

        try:
            snap_data = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return {
                "ok": False,
                "anchored": anchored,
                "error_code": "spec_snapshot_invalid",
                "reason": f"Failed to parse spec-snapshot.json: {exc}",
                "spec": None,
            }

        if not isinstance(snap_data, dict) or not isinstance(snap_data.get("spec"), dict):
            return {
                "ok": False,
                "anchored": anchored,
                "error_code": "spec_snapshot_invalid",
                "reason": "spec-snapshot.json must be a JSON object containing a 'spec' dict.",
                "spec": None,
            }

        if expected_spec_sha and snap_data.get("spec_sha256") != expected_spec_sha:
            return {
                "ok": False,
                "anchored": True,
                "error_code": "spec_snapshot_tampered",
                "reason": "spec-snapshot.json internal spec_sha256 does not match state.db run_meta.spec_sha256.",
                "expected_spec_sha256": expected_spec_sha,
                "actual_spec_sha256": snap_data.get("spec_sha256"),
                "spec": None,
            }

        try:
            verify_identity(snap_data)
        except (ValueError, TypeError, LookupError, AttributeError, ArithmeticError):
            return {"ok": False, "anchored": anchored, "error_code": "spec_snapshot_invalid",
                    "reason": "Frozen specification identity is inconsistent or unsupported.", "spec": None}

        source_spec = snap_data.get("source_spec") or snap_data["spec"]
        return {
            "ok": True,
            "anchored": anchored,
            "spec_sha256": snap_data.get("spec_sha256"),
            "snapshot_file_sha256": actual_snap_sha,
            "task_title": source_spec.get("title") if isinstance(source_spec, dict) else None,
            "memory_project_slug": source_spec.get("project_slug") if isinstance(source_spec, dict) else None,
            **identity_fields(snap_data),
            "input_manifest_sha256": snap_data.get("input_manifest_sha256"),
            "spec": snap_data["spec"],
            **{key: snap_data[key] for key in ("conservation_clauses", "mutation_tier") if key in snap_data},
        }

    def checkpoint_wal(self) -> tuple[int, int, int]:
        """Flush and truncate WAL before archiving or snapshotting."""
        with self._connect(write=False) as conn:
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            return (int(row[0]), int(row[1]), int(row[2])) if row is not None else (0, 0, 0)


from .projections import audit_run_integrity, verify_event_chain  # noqa: E402, F401

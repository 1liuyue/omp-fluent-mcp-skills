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
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ..spec_identity import identity_fields, verify_identity
from ..verdicts import Verdict
from ._grants import _GrantsMixin
from .projections import _ProjectionsMixin
from ._schema import (
    PROJECTION_SCHEMA_VERSION,
    SCHEMA_USER_VERSION,
    RunStoreError,
    _DDL,
    _MIGRATION_V2_DDL,
    _SYNC_FOLDER_MARKERS,
    _check_storage_path,
    sha256_file,
    utc_now,
)
from ._transactions import _TransactionsMixin


class RunStore(_GrantsMixin, _TransactionsMixin, _ProjectionsMixin):
    """SQLite-backed single write authority for one simulation run directory."""

    def __init__(self, run_dir: str | Path) -> None:
        raw_path = Path(run_dir)
        self._desired_journal, self._journal_warning = _check_storage_path(raw_path)
        self.run_dir = raw_path.resolve()
        self.evidence_dir = self.run_dir / ".evidence"
        self.db_path = self.evidence_dir / "state.db"

    @staticmethod
    def _ensure_schema_upgraded(conn: sqlite3.Connection) -> None:
        row = conn.execute("PRAGMA user_version").fetchone()
        ver = int(row[0]) if row is not None else 0
        if ver < 2:
            conn.executescript(_MIGRATION_V2_DDL)
        if ver < 3:
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(grants)").fetchall()}
            if "approval_method" not in cols:
                conn.execute("ALTER TABLE grants ADD COLUMN approval_method TEXT")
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
        if not self.db_path.is_file():
            raise RunStoreError(f"RunStore database not initialized: {self.db_path}")
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA synchronous = FULL")
            conn.execute("PRAGMA foreign_keys = ON")
            if write:
                self._ensure_schema_upgraded(conn)
                conn.execute("BEGIN IMMEDIATE")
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
    ) -> dict[str, Any]:
        if self.db_path.exists():
            raise RunStoreError(f"Run already initialized: {self.run_dir}")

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
            conn.execute(f"PRAGMA user_version = {SCHEMA_USER_VERSION}")
            conn.executescript(_DDL)
            conn.execute("BEGIN IMMEDIATE")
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
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'init_run', '.evidence/state.db', 0, 'ok', ?)
                """,
                (now, json.dumps({"decision": decision, "journal_mode": self._desired_journal})),
            )
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

        self.export_projections()
        return self.get_run_meta()

    def get_run_meta(self, *, flush_projections: bool = True) -> dict[str, Any]:
        with self._connect(write=False) as conn:
            row = conn.execute("SELECT * FROM run_meta WHERE id = 1").fetchone()
            assert row is not None
            data = dict(row)
        if flush_projections and data.get("projection_dirty"):
            try:
                self.export_projections()
                data["projection_dirty"] = 0
            except (OSError, sqlite3.OperationalError):
                # Keep projection_dirty=1 honestly when inspected on read-only storage
                pass
        return data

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
        self.export_projections()
        return seq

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
        self.export_projections()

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
        self.export_projections()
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
        resolved = path.resolve()
        if not resolved.is_file():
            raise RunStoreError(f"Artifact file does not exist: {resolved}")
        rel = resolved.relative_to(self.run_dir).as_posix()
        digest = sha256_file(resolved)
        size = resolved.stat().st_size
        return {"rel_path": rel, "role": role, "sha256": digest, "size_bytes": size, "producer": producer}

    @staticmethod
    def _record_artifact(conn, artifact: dict[str, Any], now: str) -> None:
        rel, role, producer = artifact["rel_path"], artifact["role"], artifact["producer"]
        digest, size = artifact["sha256"], artifact["size_bytes"]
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
            (now, rel, json.dumps({"role": role, "sha256": digest, "size_bytes": size})),
        )

    def register_artifact(self, *, path: Path, role: str, producer: str) -> dict[str, Any]:
        artifact = self._describe_artifact(path=path, role=role, producer=producer)
        now = utc_now()
        with self._connect(write=True) as conn:
            self._record_artifact(conn, artifact, now)
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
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
        allow_physical_pass: bool = False,
        approver: str | None = None,
        approval_method: str | None = None,
    ) -> dict[str, Any]:
        """Update a gate verdict in state.db (Physical PASS requires explicit out-of-band allow_physical_pass=True)."""
        if verdict == Verdict.PASS and not allow_physical_pass:
            raise RunStoreError("Physical PASS requires explicit out-of-band CLI confirmation.")
        if verdict in (Verdict.PASS, Verdict.EVIDENCE_COMPLETE, Verdict.FAIL_ACCEPTED):
            integrity = self.verify_spec_snapshot_integrity()
            if not integrity['ok']:
                raise RunStoreError(integrity['error_code'])
            spec = integrity.get('spec') or {}
            if spec.get('schema_version') == 3:
                if spec.get('execution') != 'regional_solve':
                    raise RunStoreError('regional_spec_only: no solver or acceptance evidence')
                from ..post.solve_evidence import evidence_check
                if evidence_check(self, spec)['verdict'] != Verdict.EVIDENCE_COMPLETE.value:
                    raise RunStoreError('incomplete_regional_evidence')
        now = utc_now()
        clean_approver = approver.strip() if approver and approver.strip() else None
        clean_method = approval_method.strip() if approval_method and approval_method.strip() else None
        with self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO gates (gate_id, verdict, reason, approver, approval_method, updated_utc)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(gate_id) DO UPDATE SET
                    verdict = excluded.verdict,
                    reason = excluded.reason,
                    approver = excluded.approver,
                    approval_method = excluded.approval_method,
                    updated_utc = excluded.updated_utc
                """,
                (gate_id, verdict.value, reason, clean_approver, clean_method, now),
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
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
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
            return [dict(r) for r in rows]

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
        self.export_projections()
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
        self.export_projections()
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
        now = utc_now()
        payload = json.dumps(value, ensure_ascii=False)
        with self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO run_kv (key, value_json, updated_utc)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_utc = excluded.updated_utc
                """,
                (clean_key, payload, now),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
        return {"key": clean_key, "value": value, "updated_utc": now}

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
            if val <= 0.0:
                raise RunStoreError(f"Boundary area for {k!r} must be positive, got {v!r}")
            clean[str(k)] = val
        self.set_kv("boundary_areas", clean)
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
        self.export_projections()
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
        }

    def checkpoint_wal(self) -> tuple[int, int, int]:
        """Flush and truncate WAL before archiving or snapshotting."""
        with self._connect(write=False) as conn:
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            return (int(row[0]), int(row[1]), int(row[2])) if row is not None else (0, 0, 0)


from .projections import audit_run_integrity, verify_event_chain  # noqa: E402, F401

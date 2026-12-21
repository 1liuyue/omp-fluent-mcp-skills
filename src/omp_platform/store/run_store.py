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
import os
import secrets
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from ..verdicts import Verdict

SCHEMA_USER_VERSION = 3
PROJECTION_SCHEMA_VERSION = 1
_SYNC_FOLDER_MARKERS = ("onedrive", "dropbox", "google drive", "icloud", "nutstore")

_DDL = """
CREATE TABLE IF NOT EXISTS run_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    run_id TEXT NOT NULL,
    decision TEXT NOT NULL,
    phase TEXT NOT NULL,
    status TEXT NOT NULL,
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL,
    parent_run_id TEXT,
    parent_checkpoint_sha256 TEXT,
    spec_sha256 TEXT,
    journal_mode TEXT NOT NULL,
    journal_warning TEXT,
    projection_dirty INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    utc TEXT NOT NULL,
    phase TEXT NOT NULL,
    action TEXT NOT NULL,
    target TEXT NOT NULL,
    mutating INTEGER NOT NULL,
    status TEXT NOT NULL,
    detail_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS grants (
    grant_id TEXT PRIMARY KEY,
    scope TEXT NOT NULL,
    allow_actions_json TEXT NOT NULL,
    status TEXT NOT NULL,
    challenge_nonce TEXT NOT NULL,
    proposed_by TEXT NOT NULL,
    grantor TEXT,
    approval_method TEXT,
    created_utc TEXT NOT NULL,
    activated_utc TEXT,
    revoked_utc TEXT
);

CREATE TABLE IF NOT EXISTS transactions (
    tx_id TEXT PRIMARY KEY,
    idempotency_key TEXT UNIQUE NOT NULL,
    layer TEXT NOT NULL,
    preview_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    checkpoint_ref TEXT,
    request_json TEXT NOT NULL,
    readback_json TEXT,
    error_json TEXT,
    resolution TEXT,
    operator TEXT,
    created_utc TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS artifacts (
    artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT UNIQUE NOT NULL,
    role TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    producer TEXT NOT NULL,
    pruned INTEGER NOT NULL DEFAULT 0,
    registered_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gates (
    gate_id TEXT PRIMARY KEY,
    verdict TEXT NOT NULL,
    reason TEXT NOT NULL,
    approver TEXT,
    approval_method TEXT,
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_layers (
    session_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    active_layer TEXT NOT NULL,
    updated_utc TEXT NOT NULL,
    PRIMARY KEY (session_id, run_id)
);

CREATE TABLE IF NOT EXISTS recovery_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    attempts INTEGER NOT NULL DEFAULT 0,
    consecutive_worsening INTEGER NOT NULL DEFAULT 0,
    best_residual REAL,
    halted INTEGER NOT NULL DEFAULT 0,
    halt_reason TEXT,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    max_consecutive_worsening INTEGER NOT NULL DEFAULT 1,
    worsening_factor REAL NOT NULL DEFAULT 1.05,
    history_json TEXT NOT NULL DEFAULT '[]',
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_kv (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);
"""

_MIGRATION_V2_DDL = """
CREATE TABLE IF NOT EXISTS recovery_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    attempts INTEGER NOT NULL DEFAULT 0,
    consecutive_worsening INTEGER NOT NULL DEFAULT 0,
    best_residual REAL,
    halted INTEGER NOT NULL DEFAULT 0,
    halt_reason TEXT,
    max_attempts INTEGER NOT NULL DEFAULT 3,
    max_consecutive_worsening INTEGER NOT NULL DEFAULT 1,
    worsening_factor REAL NOT NULL DEFAULT 1.05,
    history_json TEXT NOT NULL DEFAULT '[]',
    updated_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS run_kv (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_utc TEXT NOT NULL
);
"""


class RunStoreError(RuntimeError):
    """Raised when a RunStore invariant or safety check is violated."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    """Stream-compute SHA-256 without loading the whole file into memory."""
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


def _check_storage_path(run_dir: Path) -> tuple[str, str | None]:
    raw = str(run_dir)
    if raw.startswith("\\\\") or raw.startswith("//"):
        raise RunStoreError(f"UNC network paths are forbidden for RunStore: {raw}")
    lowered = raw.lower()
    for marker in _SYNC_FOLDER_MARKERS:
        if marker in lowered:
            return (
                "DELETE",
                f"Detected synced folder marker ({marker}); degraded SQLite journal_mode from WAL to DELETE.",
            )
    return ("WAL", None)


class RunStore:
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
            if spec_snap.is_file():
                snap_file_hash = sha256_file(spec_snap)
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

    def set_session_layer(self, session_id: str, layer: str) -> dict[str, Any]:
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
                (now, layer, json.dumps({"session_id": session_id, "active_layer": layer})),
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

    def propose_grant(
        self,
        *,
        scope: str,
        allow_actions: list[str] | None = None,
        proposed_by: str = "mcp-agent",
    ) -> dict[str, Any]:
        if scope not in {"read-only", "write-approved", "full-delegation"}:
            raise RunStoreError(f"Invalid grant scope: {scope!r}")
        now = utc_now()
        grant_id = f"grant-{secrets.token_hex(4)}"
        nonce = secrets.token_hex(6)
        actions = allow_actions or (["read"] if scope == "read-only" else ["read", "mesh", "solve", "deliver"])
        with self._connect(write=True) as conn:
            conn.execute(
                """
                INSERT INTO grants (
                    grant_id, scope, allow_actions_json, status, challenge_nonce,
                    proposed_by, created_utc
                ) VALUES (?, ?, ?, 'pending-human', ?, ?, ?)
                """,
                (grant_id, scope, json.dumps(actions), nonce, proposed_by, now),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'propose_grant', ?, 0, 'pending-human', ?)
                """,
                (now, grant_id, json.dumps({"scope": scope, "allow_actions": actions})),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
        return {
            "grant_id": grant_id,
            "scope": scope,
            "allow_actions": actions,
            "status": "pending-human",
            "challenge_nonce": nonce,
            "approval_command": f"omp-fluent grant approve \"{self.run_dir}\" --nonce {nonce} --grantor <your-name>",
        }

    def approve_grant_oob(
        self,
        *,
        nonce: str,
        grantor: str,
        approval_method: str = "oob-cli",
        nonce_ttl_seconds: int | None = 3600,
    ) -> dict[str, Any]:
        """Out-of-band human approval of a pending Permission Grant with nonce TTL enforcement."""
        if not grantor or not grantor.strip():
            raise RunStoreError("grantor must be a non-empty human identifier")
        method = approval_method.strip() or "oob-cli"
        now_dt = datetime.now(timezone.utc)
        now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._connect(write=True) as conn:
            row = conn.execute(
                "SELECT * FROM grants WHERE challenge_nonce = ? AND status = 'pending-human'",
                (nonce,),
            ).fetchone()
            if row is None:
                raise RunStoreError(f"No pending grant matching nonce {nonce!r}")
            if nonce_ttl_seconds is not None and nonce_ttl_seconds > 0:
                created_raw = str(row["created_utc"])
                try:
                    created_dt = datetime.strptime(created_raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                except ValueError:
                    created_dt = datetime.fromisoformat(created_raw.replace("Z", "+00:00"))
                age_s = (now_dt - created_dt).total_seconds()
                if age_s > float(nonce_ttl_seconds):
                    raise RunStoreError(
                        f"Grant challenge nonce {nonce!r} expired (age {age_s:.0f}s > TTL {nonce_ttl_seconds}s); "
                        "propose a fresh grant."
                    )
            grant_id = str(row["grant_id"])
            conn.execute(
                "UPDATE grants SET status = 'revoked', revoked_utc = ? WHERE status = 'active'",
                (now,),
            )
            conn.execute(
                "UPDATE grants SET status = 'active', grantor = ?, approval_method = ?, activated_utc = ? WHERE grant_id = ?",
                (grantor.strip(), method, now, grant_id),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'approve_grant_oob', ?, 1, 'active', ?)
                """,
                (
                    now,
                    grant_id,
                    json.dumps({"grantor": grantor.strip(), "scope": row["scope"], "approval_method": method}),
                ),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
        return {
            "grant_id": grant_id,
            "scope": str(row["scope"]),
            "status": "active",
            "grantor": grantor.strip(),
            "approval_method": method,
            "activated_utc": now,
        }

    def revoke_active_grant(self, *, reason: str = "revoked") -> dict[str, Any]:
        now = utc_now()
        with self._connect(write=True) as conn:
            cur = conn.execute(
                "UPDATE grants SET status = 'revoked', revoked_utc = ? WHERE status = 'active'",
                (now,),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'frame', 'revoke_grant', 'grants', 1, 'revoked', ?)
                """,
                (now, json.dumps({"revoked_count": cur.rowcount, "reason": reason})),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
        return {"revoked_count": cur.rowcount, "status": "revoked"}

    def get_active_grant(self) -> dict[str, Any] | None:
        with self._connect(write=False) as conn:
            row = conn.execute("SELECT * FROM grants WHERE status = 'active' LIMIT 1").fetchone()
            if row is None:
                return None
            out = dict(row)
            out["allow_actions"] = json.loads(out.pop("allow_actions_json"))
            return out

    def has_unresolved_transactions(self) -> list[dict[str, Any]]:
        with self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT tx_id, idempotency_key, status, updated_utc FROM transactions "
                "WHERE status IN ('pending', 'unknown-interrupted')"
            ).fetchall()
            return [dict(r) for r in rows]

    def begin_transaction(
        self,
        *,
        idempotency_key: str,
        layer: str,
        preview_sha256: str,
        request: dict[str, Any],
    ) -> tuple[dict[str, Any], bool]:
        """Insert a ``pending`` Saga row or return an existing row for ``idempotency_key``."""
        now = utc_now()
        with self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT * FROM transactions WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                return dict(existing), True

            unresolved = conn.execute(
                "SELECT tx_id, status FROM transactions WHERE status IN ('pending', 'unknown-interrupted')"
            ).fetchall()
            if unresolved:
                ids = [f"{r['tx_id']}({r['status']})" for r in unresolved]
                raise RunStoreError(
                    f"Writes frozen due to unresolved transaction(s): {', '.join(ids)}. Run `omp-fluent recover-tx`."
                )

            tx_id = f"tx-{secrets.token_hex(4)}"
            conn.execute(
                """
                INSERT INTO transactions (
                    tx_id, idempotency_key, layer, preview_sha256, status,
                    request_json, created_utc, updated_utc
                ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (tx_id, idempotency_key, layer, preview_sha256, json.dumps(request, ensure_ascii=False), now, now),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, ?, 'tx_pending', ?, 1, 'pending', ?)
                """,
                (now, layer, tx_id, json.dumps({"idempotency_key": idempotency_key})),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            assert row is not None
        self.export_projections()
        return dict(row), False

    def finalize_transaction(
        self,
        *,
        tx_id: str,
        status: str,
        checkpoint_ref: str | None = None,
        readback: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if status not in {"committed", "rolled_back", "unknown-interrupted"}:
            raise RunStoreError(f"Invalid terminal transaction status: {status!r}")
        now = utc_now()
        with self._connect(write=True) as conn:
            conn.execute(
                """
                UPDATE transactions
                SET status = ?, checkpoint_ref = COALESCE(?, checkpoint_ref),
                    readback_json = ?, error_json = ?, updated_utc = ?
                WHERE tx_id = ?
                """,
                (
                    status,
                    checkpoint_ref,
                    json.dumps(readback, ensure_ascii=False) if readback is not None else None,
                    json.dumps(error, ensure_ascii=False) if error is not None else None,
                    now,
                    tx_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'solve', 'tx_finalize', ?, 1, ?, ?)
                """,
                (now, tx_id, status, json.dumps({"error": error} if error else {"readback_ok": True})),
            )
            if status == "committed":
                conn.execute(
                    "UPDATE gates SET verdict = ?, reason = ?, updated_utc = ? WHERE gate_id = 'solve_integrity'",
                    (Verdict.EVIDENCE_COMPLETE.value, f"transaction {tx_id} verified via readback", now),
                )
            elif status == "unknown-interrupted":
                conn.execute(
                    "UPDATE gates SET verdict = ?, reason = ?, updated_utc = ? WHERE gate_id = 'solve_integrity'",
                    (Verdict.BLOCKED.value, f"transaction {tx_id} entered unknown-interrupted", now),
                )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            assert row is not None
        self.export_projections()
        return dict(row)

    def recover_transaction(
        self,
        *,
        tx_id: str,
        resolution: str,
        operator: str,
        approval_method: str = "oob-recover-tx",
    ) -> dict[str, Any]:
        if resolution not in {"rollback-verified", "mark-aborted", "reconciled"}:
            raise RunStoreError(f"Invalid recovery resolution: {resolution!r}")
        if not operator or not operator.strip():
            raise RunStoreError("operator must be a non-empty human identifier")
        method = approval_method.strip() or "oob-recover-tx"
        now = utc_now()
        new_status = "committed" if resolution == "reconciled" else "rolled_back"
        with self._connect(write=True) as conn:
            row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            if row is None:
                raise RunStoreError(f"Unknown transaction id: {tx_id}")
            if row["status"] not in {"pending", "unknown-interrupted"}:
                raise RunStoreError(f"Transaction {tx_id} is already terminal ({row['status']})")
            conn.execute(
                """
                UPDATE transactions
                SET status = ?, resolution = ?, operator = ?, updated_utc = ?
                WHERE tx_id = ?
                """,
                (new_status, resolution, operator.strip(), now, tx_id),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'solve', 'recover_tx', ?, 1, ?, ?)
                """,
                (
                    now,
                    tx_id,
                    new_status,
                    json.dumps({"resolution": resolution, "operator": operator.strip(), "approval_method": method}),
                ),
            )
            remaining = conn.execute(
                "SELECT COUNT(*) AS cnt FROM transactions WHERE status IN ('pending', 'unknown-interrupted')"
            ).fetchone()
            if remaining is not None and int(remaining["cnt"]) == 0:
                if resolution == "reconciled":
                    gate_verdict = Verdict.EVIDENCE_COMPLETE.value
                    gate_reason = f"transaction {tx_id} reconciled by {operator.strip()}"
                else:
                    gate_verdict = Verdict.UNKNOWN.value
                    gate_reason = f"transaction {tx_id} recovered ({resolution}) by {operator.strip()}; re-verification required"
                conn.execute(
                    "UPDATE gates SET verdict = ?, reason = ?, approver = ?, approval_method = ?, updated_utc = ? WHERE gate_id = 'solve_integrity'",
                    (gate_verdict, gate_reason, operator.strip(), method, now),
                )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            updated = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            assert updated is not None
        self.export_projections()
        return dict(updated)

    def register_artifact(self, *, path: Path, role: str, producer: str) -> dict[str, Any]:
        resolved = path.resolve()
        if not resolved.is_file():
            raise RunStoreError(f"Artifact file does not exist: {resolved}")
        rel = resolved.relative_to(self.run_dir).as_posix()
        digest = sha256_file(resolved)
        size = resolved.stat().st_size
        now = utc_now()
        with self._connect(write=True) as conn:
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
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
        self.export_projections()
        return {"rel_path": rel, "role": role, "sha256": digest, "size_bytes": size, "producer": producer}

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
            return {
                "config": {
                    "max_attempts": int(row["max_attempts"]),
                    "max_consecutive_worsening": int(row["max_consecutive_worsening"]),
                    "worsening_factor": float(row["worsening_factor"]),
                },
                "attempts": int(row["attempts"]),
                "consecutive_worsening": int(row["consecutive_worsening"]),
                "best_residual": float(row["best_residual"]) if row["best_residual"] is not None else None,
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
        with self._connect(write=True) as conn:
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
                VALUES (?, 'solve', 'recovery_diagnose', 'recovery_state', 0, ?, ?)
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

        actual_snap_sha = sha256_file(snap_path)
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
            snap_data = json.loads(snap_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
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

        return {
            "ok": True,
            "anchored": anchored,
            "spec_sha256": snap_data.get("spec_sha256"),
            "snapshot_file_sha256": actual_snap_sha,
            "spec": snap_data["spec"],
        }

    def checkpoint_wal(self) -> tuple[int, int, int]:
        """Flush and truncate WAL before archiving or snapshotting."""
        with self._connect(write=False) as conn:
            row = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
            return (int(row[0]), int(row[1]), int(row[2])) if row is not None else (0, 0, 0)

    def export_projections(self) -> None:
        """Deterministically project SQLite state into read-only human/tool files."""
        with self._connect(write=False) as conn:
            meta = dict(conn.execute("SELECT * FROM run_meta WHERE id = 1").fetchone())
            grants = [dict(r) for r in conn.execute("SELECT * FROM grants ORDER BY rowid ASC").fetchall()]
            gates = [dict(r) for r in conn.execute("SELECT * FROM gates ORDER BY gate_id ASC").fetchall()]
            txs = [dict(r) for r in conn.execute("SELECT * FROM transactions ORDER BY rowid ASC").fetchall()]
            artifacts = [dict(r) for r in conn.execute("SELECT * FROM artifacts ORDER BY artifact_id ASC").fetchall()]
            events = [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY seq ASC").fetchall()]
            rec_row = (
                conn.execute("SELECT * FROM recovery_state WHERE id = 1").fetchone()
                if self._table_exists(conn, "recovery_state")
                else None
            )
            kv_rows = (
                conn.execute("SELECT key, value_json FROM run_kv ORDER BY key ASC").fetchall()
                if self._table_exists(conn, "run_kv")
                else []
            )

        active_grant = next((g for g in grants if g["status"] == "active"), None)
        kv_map = {str(r["key"]): json.loads(r["value_json"]) for r in kv_rows}
        recovery_summary = (
            {
                "attempts": int(rec_row["attempts"]),
                "max_attempts": int(rec_row["max_attempts"]),
                "halted": bool(rec_row["halted"]),
                "halt_reason": rec_row["halt_reason"],
                "best_residual": float(rec_row["best_residual"]) if rec_row["best_residual"] is not None else None,
                "updated_utc": rec_row["updated_utc"],
            }
            if rec_row is not None
            else None
        )
        run_doc = {
            "schema_version": PROJECTION_SCHEMA_VERSION,
            "projection_note": "Read-only projection exported from .evidence/state.db",
            "run_id": meta["run_id"],
            "decision": meta["decision"],
            "phase": meta["phase"],
            "status": meta["status"],
            "created_utc": meta["created_utc"],
            "updated_utc": meta["updated_utc"],
            "parent_run": (
                {
                    "parent_run_id": meta["parent_run_id"],
                    "parent_checkpoint_sha256": meta["parent_checkpoint_sha256"],
                }
                if meta["parent_run_id"]
                else None
            ),
            "spec_sha256": meta["spec_sha256"],
            "spec_snapshot_sha256": kv_map.get("spec_snapshot_sha256"),
            "storage": {
                "journal_mode": meta["journal_mode"],
                "warning": meta["journal_warning"],
            },
            "active_grant": (
                {
                    "grant_id": active_grant["grant_id"],
                    "scope": active_grant["scope"],
                    "grantor": active_grant["grantor"],
                    "approval_method": active_grant.get("approval_method"),
                    "activated_utc": active_grant["activated_utc"],
                }
                if active_grant
                else None
            ),
            "gates": gates,
            "transaction_count": len(txs),
            "unresolved_transactions": [
                t["tx_id"] for t in txs if t["status"] in {"pending", "unknown-interrupted"}
            ],
            "recovery": recovery_summary,
            "cached_boundary_areas": sorted(kv_map["boundary_areas"].keys())
            if isinstance(kv_map.get("boundary_areas"), dict)
            else [],
            "solver_mode": kv_map.get("solver_mode"),
        }
        manifest_doc = {
            "schema_version": PROJECTION_SCHEMA_VERSION,
            "projection_note": "Read-only projection exported from .evidence/state.db",
            "run_id": meta["run_id"],
            "updated_utc": meta["updated_utc"],
            "artifacts": artifacts,
        }
        events_lines = "".join(
            json.dumps(
                {
                    "seq": e["seq"],
                    "utc": e["utc"],
                    "phase": e["phase"],
                    "action": e["action"],
                    "target": e["target"],
                    "mutating": bool(e["mutating"]),
                    "status": e["status"],
                    "detail": json.loads(e["detail_json"]),
                },
                ensure_ascii=False,
            )
            + "\n"
            for e in events
        )
        readme_lines = [
            f"# Run: {meta['run_id']}",
            "",
            f"- **Decision**: {meta['decision']}",
            f"- **Phase**: `{meta['phase']}`",
            f"- **Active Grant**: `{active_grant['scope']}` by `{active_grant['grantor']}`"
            if active_grant
            else "- **Active Grant**: `none` (writes blocked until out-of-band approval)",
            f"- **Transactions**: {len(txs)} (unresolved: {len(run_doc['unresolved_transactions'])})",
            f"- **Registered Artifacts**: {len(artifacts)}",
            "",
            "> Read-only projection generated from `.evidence/state.db`.",
            "",
        ]

        _atomic_write_text(self.run_dir / "run.json", json.dumps(run_doc, ensure_ascii=False, indent=2) + "\n")
        _atomic_write_text(
            self.run_dir / "manifest.json", json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n"
        )
        _atomic_write_text(self.evidence_dir / "events.jsonl", events_lines)
        _atomic_write_text(self.run_dir / "README.md", "\n".join(readme_lines))

        with self._connect(write=True) as conn:
            conn.execute("UPDATE run_meta SET projection_dirty = 0 WHERE id = 1")

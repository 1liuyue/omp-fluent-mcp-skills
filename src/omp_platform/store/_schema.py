"""SQLite schema DDL, migrations, and shared primitives for RunStore."""
from __future__ import annotations

from pathlib import Path

from ..utils import sha256_file, utc_now_z as utc_now

SCHEMA_USER_VERSION = 3
PROJECTION_SCHEMA_VERSION = 1
FINAL_SOLUTION_FILES = {
    "final_case": "solve/final/final.cas.h5",
    "final_data": "solve/final/final.dat.h5",
    "reload_receipt": "solve/final/reload-receipt.json",
}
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

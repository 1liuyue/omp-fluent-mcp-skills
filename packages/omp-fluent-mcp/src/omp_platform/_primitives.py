"""Shared zero-Fluent primitives for timestamps, digests, decoding, and run docs."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any


def utc_now() -> str:
    """Return the canonical UTC ISO-8601 timestamp string."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: str | Path, *, chunk_size: int = 1024 * 1024) -> str:
    """Stream-hash a file with SHA-256 and return the lowercase hex digest."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


def decode_fluent_text(raw: bytes) -> tuple[str, str]:
    """Decode Fluent output bytes as UTF-8 first, then Windows GBK without mojibake."""
    for encoding in ("utf-8", "gbk"):
        try:
            return raw.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return raw.decode("gbk", errors="replace"), "gbk+replace"


def load_run_doc(run_dir: str | Path) -> tuple[Any, dict[str, Any]]:
    """Load and validate a run directory's ``run.json`` through RunArtifactStore."""
    from .evidence_io import RunArtifactStore, resolve_run_dir

    store = RunArtifactStore(resolve_run_dir(run_dir))
    payload = json.loads(store.path_for("run.json").read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("run.json must be an object")
    return store, payload

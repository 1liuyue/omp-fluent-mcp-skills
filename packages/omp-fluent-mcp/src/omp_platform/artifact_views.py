"""Read-only, manifest-backed views over one run's artifacts.

The three public functions are deliberately narrow:

* ``list_artifacts`` returns metadata only, never file contents.
* ``show_artifact`` returns a bounded text preview for text artifacts and
  metadata only for binary artifacts, never raw bytes.
* ``export_artifact`` copies one artifact outside the run with explicit
  overwrite confirmation and a post-copy digest check.

Every path that reaches the filesystem is resolved through
:meth:`RunArtifactStore.path_for`, so absolute paths, ``..`` traversal and
symlinks that escape the run are rejected before any read or copy.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from typing import Any

from .evidence_io import RunArtifactStore, RunLayout

_TEXT_SUFFIXES = frozenset({".json", ".md", ".txt", ".csv"})
_CHUNK = 1024 * 1024


def _run_store(run_dir: str | Path) -> RunArtifactStore:
    return RunArtifactStore(run_dir)


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
    except ValueError:
        return False
    return True


def _inspect_file(path: Path, *, prefix_bytes: int = 0) -> tuple[str, int, bytes]:
    """Return full-file sha256, full size and an optional bounded byte prefix."""
    digest = hashlib.sha256()
    size = 0
    remaining = max(0, int(prefix_bytes))
    chunks: list[bytes] = []
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            size += len(chunk)
            digest.update(chunk)
            if remaining:
                take = chunk[:remaining]
                chunks.append(take)
                remaining -= len(take)
    return digest.hexdigest(), size, b"".join(chunks)


def _resolve_artifact(run_dir: str | Path, path: str | Path) -> tuple[RunArtifactStore, Path, str]:
    store = _run_store(run_dir)
    target = store.path_for(path)
    if not target.is_file():
        raise FileNotFoundError(f"artifact does not exist in run: {path!r}")
    return store, target, target.relative_to(store.run_dir).as_posix()


def list_artifacts(
    run_dir: str | Path,
    step: str | None = None,
    result_version: str | None = None,
    kind: str | None = None,
) -> dict[str, Any]:
    """List artifact metadata from the run manifest, without reading artifacts.

    Optional filters match the manifest fields ``step``, ``result_version`` and
    ``kind`` exactly. The returned ``artifacts`` value is always a list sorted
    by canonical id so repeated calls are stable.
    """
    _run_store(run_dir)  # validate the run directory even when the manifest is empty
    manifest = RunLayout(run_dir).read_manifest()
    raw_artifacts = manifest.get("artifacts", {})
    if not isinstance(raw_artifacts, dict):
        raw_artifacts = {}

    artifacts: list[dict[str, Any]] = []
    for canonical_id, entry in raw_artifacts.items():
        if not isinstance(entry, dict):
            continue
        if step is not None and entry.get("step") != step:
            continue
        if result_version is not None and entry.get("result_version") != result_version:
            continue
        if kind is not None and entry.get("kind") != kind:
            continue
        row = dict(entry)
        row["id"] = str(canonical_id)
        artifacts.append(row)
    artifacts.sort(key=lambda row: str(row["id"]))

    return {
        "schema": manifest.get("schema", "run-layout/1"),
        "count": len(artifacts),
        "filters": {
            "step": step,
            "result_version": result_version,
            "kind": kind,
        },
        "artifacts": artifacts,
    }


def show_artifact(
    run_dir: str | Path,
    path: str | Path,
    max_bytes: int = 65536,
) -> dict[str, Any]:
    """Return a bounded preview of one artifact inside the run.

    JSON/MD/TXT/CSV artifacts return a UTF-8 text preview truncated at
    ``max_bytes``. All other artifacts return metadata only; no bytes are ever
    included in the response. For binary artifacts ``truncated`` is ``True``
    because the content is intentionally withheld.
    """
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
        raise ValueError("max_bytes must be a non-negative integer")

    _store, target, relative = _resolve_artifact(run_dir, path)
    suffix = target.suffix.lower()
    is_text = suffix in _TEXT_SUFFIXES
    digest, size, prefix = _inspect_file(target, prefix_bytes=max_bytes if is_text else 0)

    result: dict[str, Any] = {
        "path": relative,
        "media_type": "text" if is_text else "binary",
        "size": size,
        "sha256": digest,
        "truncated": (size > max_bytes) if is_text else True,
    }
    if is_text:
        result["encoding"] = "utf-8"
        result["text"] = prefix.decode("utf-8", errors="replace")
    else:
        result["encoding"] = None
        result["text"] = None
    return result


def export_artifact(
    run_dir: str | Path,
    path: str | Path,
    destination: str | Path,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Copy one in-run artifact to an external destination.

    The destination must resolve outside ``run_dir``. An existing destination
    is refused unless ``overwrite=True``. The copy lands through a temporary
    file in the destination directory and is verified by sha256 and size
    before it is made visible.
    """
    _store, source, relative = _resolve_artifact(run_dir, path)
    target = Path(destination).expanduser().resolve()
    if _is_relative_to(target, _store.run_dir):
        raise ValueError("export destination must be outside the source run")

    existed = target.exists()
    if existed and target.is_dir():
        raise IsADirectoryError(f"export destination is a directory: {target}")
    if existed and not overwrite:
        raise FileExistsError(f"export destination already exists: {target}")

    source_sha256, source_size, _ = _inspect_file(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
    )
    os.close(fd)
    temporary = Path(temporary_name)
    try:
        shutil.copy2(source, temporary)
        destination_sha256, destination_size, _ = _inspect_file(temporary)
        if destination_sha256 != source_sha256 or destination_size != source_size:
            raise OSError("export verification failed: source and destination differ")
        if overwrite:
            os.replace(temporary, target)
        else:
            # A plain rename would replace an existing file on POSIX. A hard
            # link is atomic and fails if the destination appeared meanwhile;
            # the exclusive-create fallback covers filesystems without links.
            try:
                os.link(temporary, target)
            except OSError as exc:
                if target.exists():
                    raise FileExistsError(
                        f"export destination already exists: {target}"
                    ) from exc
                # omp-portable-adapter: an export copy lands outside the run; the run itself is unchanged.
                with temporary.open("rb") as source_handle, target.open("xb") as target_handle:
                    shutil.copyfileobj(source_handle, target_handle)
    finally:
        if temporary.exists():
            temporary.unlink()

    return {
        "source": relative,
        "destination": str(target),
        "source_sha256": source_sha256,
        "destination_sha256": destination_sha256,
        "source_size": source_size,
        "destination_size": destination_size,
        "size": source_size,
        "overwritten": existed,
    }

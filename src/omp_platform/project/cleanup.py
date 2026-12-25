"""Safe checkpoint cleanup: verifies live SHA-256 of solve/final/ and never deletes state.db* or final results."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT

_PROTECTED_PREFIXES = (
    "solve/final/",
    ".evidence/",
    "input/",
    "result/",
)
_PROTECTED_FILES = frozenset({"run.json", "manifest.json", "README.md"})


class CleanupError(RuntimeError):
    """Structured error raised when checkpoint cleanup preconditions fail."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _is_protected(rel_posix: str) -> bool:
    if rel_posix in _PROTECTED_FILES:
        return True
    return any(rel_posix.startswith(prefix) for prefix in _PROTECTED_PREFIXES)


def _verify_final_artifacts_live(store: RunStore) -> list[dict[str, Any]]:
    """Recompute live SHA-256 of every registered solve/final/ artifact in state.db."""
    artifacts = store.list_artifacts()
    final_arts = [
        art
        for art in artifacts
        if str(art.get("rel_path", "")).replace("\\", "/").startswith("solve/final/")
    ]
    if not final_arts:
        raise CleanupError(
            "final_artifact_missing",
            "Refusing to clean checkpoints: no registered artifacts under solve/final/ in state.db.",
        )

    verified: list[dict[str, Any]] = []
    for art in final_arts:
        rel = str(art["rel_path"]).replace("\\", "/")
        expected_sha = str(art["sha256"])
        try:
            target = resolve_confined_path(store.run_dir / rel, [store.run_dir / "solve" / "final"], must_exist=True)
        except PathSecurityError as exc:
            raise CleanupError("final_artifact_unverified", f"Final artifact missing or unsafe ({rel}): {exc}") from exc
        if not target.is_file():
            raise CleanupError("final_artifact_unverified", f"Final artifact is not a regular file: {rel}")
        live_sha = sha256_file(target)
        if live_sha != expected_sha:
            raise CleanupError(
                "final_artifact_hash_mismatch",
                f"Live SHA-256 mismatch for {rel}: expected {expected_sha}, got {live_sha}.",
            )
        verified.append({"rel_path": rel, "sha256": live_sha, "size_bytes": target.stat().st_size})
    return verified


def _find_child_checkpoint_hashes(store: RunStore) -> set[str]:
    """Return all parent_checkpoint_sha256 values referenced by sibling child Runs in the same runs/ directory."""
    parent_run_id = str(store.get_run_meta(flush_projections=False)["run_id"])
    runs_root = store.run_dir.parent
    protected_hashes: set[str] = set()
    if not runs_root.is_dir():
        return protected_hashes
    for sibling in runs_root.iterdir():
        if not sibling.is_dir() or sibling.resolve() == store.run_dir.resolve():
            continue
        if not (sibling / ".evidence" / "state.db").is_file():
            continue
        try:
            sib_meta = RunStore(sibling).get_run_meta(flush_projections=False)
        except Exception:  # noqa: BLE001
            continue
        if sib_meta.get("parent_run_id") == parent_run_id and sib_meta.get("parent_checkpoint_sha256"):
            protected_hashes.add(str(sib_meta["parent_checkpoint_sha256"]))
    return protected_hashes


def cleanup_run(
    run_dir: str | Path,
    *,
    dry_run: bool = True,
    keep_latest_checkpoints: int = 0,
    require_final_artifacts: bool = True,
) -> dict[str, Any]:
    """Clean intermediate files under `solve/checkpoints/` while protecting `solve/final/` and `.evidence/state.db*`.

    Default is `dry_run=True` (preview only).
    """
    if isinstance(keep_latest_checkpoints, bool) or keep_latest_checkpoints < 0:
        raise CleanupError("invalid_keep_count", "keep_latest_checkpoints must be a non-negative integer.")

    store = RunStore(run_dir)
    if not store.db_path.is_file():
        raise CleanupError("run_not_found", f"Run state.db not found in {store.run_dir}")

    # Block cleanup if any transaction is in unknown-interrupted or pending
    unresolved = [tx for tx in store.list_transactions() if tx.get("status") in {"unknown-interrupted", "pending"}]
    if unresolved:
        raise CleanupError(
            "run_interrupted",
            "Refusing to clean checkpoints while pending or unknown-interrupted transactions exist; resolve first.",
        )

    verified_final: list[dict[str, Any]] = []
    if require_final_artifacts:
        verified_final = _verify_final_artifacts_live(store)

    ckpt_dir = store.run_dir / "solve" / "checkpoints"
    candidates: list[Path] = []
    if ckpt_dir.is_dir():
        for item in ckpt_dir.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(store.run_dir).as_posix()
            if _is_protected(rel):
                continue
            try:
                safe_item = resolve_confined_path(item, [ckpt_dir], must_exist=True)
            except PathSecurityError:
                continue
            candidates.append(safe_item)

    def _ckpt_group_key(path: Path) -> str:
        rel_posix = path.relative_to(ckpt_dir).as_posix()
        for suffix in (".cas.h5", ".dat.h5", ".msh.h5", ".ckpt.json", ".cas", ".dat", ".trn", ".bak"):
            if rel_posix.endswith(suffix):
                return rel_posix[: -len(suffix)]
        return rel_posix

    # Study checkpoints are measurements, not scratch files. Keep the complete terminal window.
    integrity = store.verify_spec_snapshot_integrity()
    if not integrity['ok']:
        raise CleanupError('invalid_snapshot', 'Cannot establish checkpoint dependencies')
    point = (integrity.get('spec') or {}).get('study_point')
    protected = set()
    if point:
        from ..studies.study import load
        control = RunStore(resolve_confined_path(store.run_dir.parent/point['control'], [store.run_dir.parent]))
        window = load(control)['plan']['iteration_window']
        for tx in reversed(store.list_transactions()):
            if tx['status']=='committed' and ':part:' in tx['idempotency_key']:
                record = json.loads(tx['readback_json'])
                if record.get('batches'):
                    protected.add(record['resume_ref'].removeprefix('pyfluent-ckpt-'))
                    if len(protected) >= window:
                        break
    # Group paired checkpoint artifacts (e.g. foo.cas.h5 + foo.dat.h5 + foo.ckpt.json) so keep_latest never splits a set.
    groups: dict[str, list[Path]] = {}
    for p in candidates:
        groups.setdefault(_ckpt_group_key(p), []).append(p)
    ordered_groups = sorted(
        groups.items(),
        key=lambda kv: (max(f.stat().st_mtime for f in kv[1]), kv[0]),
        reverse=True,
    )
    child_protected_hashes = _find_child_checkpoint_hashes(store)
    kept: list[Path] = []
    to_delete: list[Path] = []
    for idx, (_gkey, gfiles) in enumerate(ordered_groups):
        referenced_by_child = bool(child_protected_hashes) and any(sha256_file(f) in child_protected_hashes for f in gfiles)
        if idx < keep_latest_checkpoints or _gkey in protected or referenced_by_child:
            kept.extend(gfiles)
        else:
            to_delete.extend(gfiles)

    reclaim_bytes = sum(p.stat().st_size for p in to_delete)
    deleted_rel: list[str] = []
    kept_rel = [p.relative_to(store.run_dir).as_posix() for p in kept]
    planned_rel = [p.relative_to(store.run_dir).as_posix() for p in to_delete]

    if not dry_run and to_delete:
        reclaimed_actual = 0
        failed_rel: str | None = None
        current_rel = ""
        try:
            for path in to_delete:
                current_rel = path.relative_to(store.run_dir).as_posix()
                # Double-check confinement right before unlink
                safe = resolve_confined_path(path, [ckpt_dir], must_exist=True)
                size_i = safe.stat().st_size
                safe.unlink()
                deleted_rel.append(current_rel)
                reclaimed_actual += size_i
        except BaseException as exc:
            failed_rel = f"{current_rel}: {type(exc).__name__}: {exc}"
            raise
        finally:
            if deleted_rel or failed_rel is not None:
                store.append_event(
                    phase="deliver",
                    action="cleanup_checkpoints",
                    target="solve/checkpoints",
                    mutating=True,
                    status="partial" if failed_rel is not None else "ok",
                    detail={
                        "deleted_count": len(deleted_rel),
                        "reclaimed_bytes": reclaimed_actual,
                        "kept_count": len(kept_rel),
                        "verified_final_count": len(verified_final),
                        **({"failed": failed_rel} if failed_rel is not None else {}),
                    },
                )

    return {
        "status": "preview" if dry_run else "cleaned",
        "dry_run": dry_run,
        "verdict": MECHANICAL_MAX_VERDICT.value,
        "run_dir": str(store.run_dir),
        "verified_final_artifacts": verified_final,
        "planned_delete": planned_rel,
        "deleted": deleted_rel,
        "kept_checkpoints": kept_rel,
        "reclaim_bytes": reclaim_bytes,
    }

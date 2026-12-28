"""Safe checkpoint cleanup: verifies live SHA-256 of solve/final/ and never deletes state.db* or final results."""
from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
import sqlite3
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
            target = resolve_confined_path(store.run_dir / rel, [store.run_dir], must_exist=True)
            if not target.is_relative_to(store.run_dir / "solve" / "final"):
                raise PathSecurityError("Outside final directory")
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
            resolve_confined_path(sibling / ".evidence/state.db", [runs_root], must_exist=True)
            sib_meta = RunStore(sibling).get_run_meta(flush_projections=False)
        except Exception as exc:
            raise CleanupError("unverified_lineage", "Cannot establish child checkpoint references") from exc
        if sib_meta.get("parent_run_id") == parent_run_id and sib_meta.get("parent_checkpoint_sha256"):
            protected_hashes.add(str(sib_meta["parent_checkpoint_sha256"]))
    return protected_hashes


def _recovery_label(store: RunStore) -> str | None:
    """A recovery rollback can depend on a segment outside the retained tail."""
    from ..tx.spec_compiler import _unique_fields

    # RunStore tolerates missing legacy extensions for display. Deletion needs
    # the explicit rollback reference, including an explicitly recorded null.
    try:
        with store._connect(write=False) as db:
            row = db.execute("SELECT r.halted, k.value_json FROM recovery_state AS r "
                             "LEFT JOIN run_kv AS k ON k.key='recovery_state_ext' WHERE r.id=1").fetchone()
        if row is None:
            return None
        if row["halted"] != 0:
            raise CleanupError("recovery_halted", "Preserve checkpoints while recovery is halted.")
        ref = json.loads(row["value_json"], object_pairs_hook=_unique_fields)["best_checkpoint_ref"]
    except (ValueError, KeyError, TypeError, sqlite3.Error) as exc:
        raise CleanupError("unverified_recovery_reference", "Cannot establish the recovery checkpoint.") from exc
    if ref is None:
        return None
    prefix = "pyfluent-ckpt-"
    if not isinstance(ref, str) or not ref.startswith(prefix):
        raise CleanupError("unverified_recovery_reference", "Unknown recovery checkpoint reference.")
    label = ref.removeprefix(prefix)
    if not label or any(not (c.isalnum() or c in "-_") for c in label):
        raise CleanupError("unverified_recovery_reference", "Ambiguous recovery checkpoint label.")
    return label


def _segment_records(store, job):
    """Only the completed worker's own checkpoint sets qualify for automatic selection."""
    from ..post.solve_evidence import verified_solution
    from ..tx.segments import checked_checkpoint

    try:
        _, source = verified_solution(store, verify_fields=True)
        if not job or job["detail"] != source["tx_id"]:
            raise ValueError("wrong_terminal_job")
        records = {}
        for tx in store.list_transactions():
            if tx["status"] == "committed" and tx["idempotency_key"].startswith(job["job_id"] + ":part:"):
                record = json.loads(tx["readback_json"])
                records[record["resume_ref"].removeprefix("pyfluent-ckpt-")] = record
        if records:
            checked_checkpoint(store.run_dir, records[next(reversed(records))])
        return records
    except (KeyError, ValueError, TypeError, OSError) as exc:
        raise CleanupError("unverified_cleanup_evidence", str(exc)) from exc


def _verify_group(store, record):
    from ..tx.segments import checked_checkpoint
    try:
        checked_checkpoint(store.run_dir, record)
    except (KeyError, ValueError, TypeError, OSError) as exc:
        raise CleanupError("checkpoint_changed", str(exc)) from exc


def cleanup_run(
    run_dir: str | Path,
    *,
    dry_run: bool = True,
    keep_latest_checkpoints: int = 0,
    require_final_artifacts: bool = True,
    target_free_gb: float | None = None,
    obsolete_segments: bool = False,
) -> dict[str, Any]:
    """Clean intermediate files under `solve/checkpoints/` while protecting `solve/final/` and `.evidence/state.db*`.

    Default is `dry_run=True` (preview only).
    """
    if type(keep_latest_checkpoints) is not int or keep_latest_checkpoints < 0:
        raise CleanupError("invalid_keep_count", "keep_latest_checkpoints must be a non-negative integer.")
    if type(dry_run) is not bool or require_final_artifacts is not True:
        raise CleanupError("invalid_cleanup_policy", "Final artifacts and explicit boolean dry_run required.")
    if type(obsolete_segments) is not bool or (obsolete_segments and target_free_gb is not None):
        raise CleanupError("invalid_cleanup_policy", "Select either a free-space target or obsolete segments.")
    target = None
    if target_free_gb is not None:
        if (type(target_free_gb) not in (int, float) or not 0 < target_free_gb < 1e10):
            raise CleanupError("invalid_disk_target", "Expected a positive finite disk target in GB.")
        target = math.ceil(target_free_gb * 1e9)
    verified_only = obsolete_segments or target is not None
    if verified_only:
        keep_latest_checkpoints = max(1, keep_latest_checkpoints)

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

    job = store.get_kv("solve_job")
    if job is not None and job.get("state") != "completed":
        raise CleanupError("job_not_completed", "Preserve recovery data until the solve job completes.")
    recovery_label = _recovery_label(store)
    verified_final = _verify_final_artifacts_live(store)
    free = shutil.disk_usage(store.run_dir).free
    records = {}
    if verified_only:
        expected = {"solve/final/" + f for f in ("final.cas.h5", "final.dat.h5", "reload-receipt.json")}
        if not expected.issubset(a["rel_path"] for a in verified_final):
            raise CleanupError("incomplete_final_set", "A registered final pair and reload receipt are required.")
        records = _segment_records(store, job)
        if not dry_run:
            grant = store.get_active_grant()
            if not grant or "deliver" not in grant["allow_actions"] or grant["scope"] == "read-only":
                raise CleanupError("permission_denied", "Targeted cleanup needs an active deliver grant.")

    ckpt_dir = store.run_dir / "solve" / "checkpoints"
    candidates: list[Path] = []
    if ckpt_dir.is_dir():
        try:
            resolve_confined_path(ckpt_dir, [store.run_dir], must_exist=True)
        except PathSecurityError as exc:
            raise CleanupError("unsafe_checkpoint_root", str(exc)) from exc
        for item in ckpt_dir.rglob("*"):
            if not item.is_file():
                continue
            rel = item.relative_to(store.run_dir).as_posix()
            if _is_protected(rel):
                continue
            try:
                safe_item = resolve_confined_path(item, [store.run_dir], must_exist=True)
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
    if recovery_label is not None:
        protected.add(recovery_label)
    if records:
        # Preserve the recorded tail even when later copies or restored timestamps
        # make unrelated files appear newer than the actual restart points.
        protected.update(list(records)[-keep_latest_checkpoints:])
        for key, part in records.items():
            if part.get("segment") == 0 and part.get("batches") == [] and part.get("last_iteration") is None:
                protected.add(key)
    registered = store.list_artifacts()
    for art in registered:
        path = store.run_dir / art["rel_path"]
        if path.is_relative_to(ckpt_dir):
            protected.add(_ckpt_group_key(path))
    if point:
        from ..studies.study import load
        control = RunStore(resolve_confined_path(store.run_dir.parent/point['control'], [store.run_dir.parent]))
        window = load(control)['plan']['iteration_window']
        measured = set()
        for tx in reversed(store.list_transactions()):
            if tx['status']=='committed' and ':part:' in tx['idempotency_key']:
                record = json.loads(tx['readback_json'])
                if record.get('batches'):
                    measured.add(record['resume_ref'].removeprefix('pyfluent-ckpt-'))
                    if len(measured) >= window:
                        break
        protected.update(measured)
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
    eligible = []
    for idx, (_gkey, gfiles) in enumerate(ordered_groups):
        referenced_by_child = bool(child_protected_hashes) and any(sha256_file(f) in child_protected_hashes for f in gfiles)
        safe_group = True
        if verified_only:
            names = {f.relative_to(ckpt_dir).as_posix() for f in gfiles}
            safe_group = (names == {_gkey + ext for ext in (".cas.h5", ".dat.h5", ".ckpt.json")}
                          and _gkey in records and "/" not in _gkey and all(f.stat().st_nlink == 1 for f in gfiles))
        if idx < keep_latest_checkpoints or _gkey in protected or referenced_by_child or not safe_group:
            kept.extend(gfiles)
        else:
            eligible.append(gfiles)

    selected = []
    planned = 0
    for group in reversed(eligible):
        if target is not None and free + planned >= target:
            kept.extend(group)
        else:
            if verified_only:
                _verify_group(store, records[_ckpt_group_key(group[0])])
            selected.append(group)
            planned += sum(p.stat().st_size for p in group)
    if not dry_run and target is not None and free + planned < target:
        raise CleanupError("insufficient_reclaimable_space", "Verified checkpoints cannot meet the disk target.")
    to_delete = [p for group in selected for p in group]

    reclaim_bytes = planned
    deleted_rel: list[str] = []
    kept_rel = [p.relative_to(store.run_dir).as_posix() for p in kept]
    planned_rel = [p.relative_to(store.run_dir).as_posix() for p in to_delete]

    reclaimed_actual = 0
    if not dry_run and to_delete:
        failed_rel: str | None = None
        current_rel = ""
        try:
            for group in selected:
                if verified_only:
                    if target is not None and shutil.disk_usage(store.run_dir).free >= target:
                        break
                    _verify_group(store, records[_ckpt_group_key(group[0])])
                    if store.get_active_grant() != grant:
                        raise CleanupError("dependencies_changed", "Grant changed during cleanup.")
                if store.has_unresolved_transactions() or store.get_kv("solve_job") != job:
                    raise CleanupError("run_changed", "Run changed during cleanup.")
                if (_recovery_label(store) != recovery_label or store.list_artifacts() != registered
                        or _find_child_checkpoint_hashes(store) != child_protected_hashes):
                    raise CleanupError("dependencies_changed", "Checkpoint dependencies changed during cleanup.")
                for path in group:
                    current_rel = path.relative_to(store.run_dir).as_posix()
                    safe = resolve_confined_path(path, [store.run_dir], must_exist=True)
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

    after = shutil.disk_usage(store.run_dir).free if not dry_run else free
    if not dry_run:
        kept_rel.extend(rel for rel in planned_rel if rel not in deleted_rel)
    return {
        "status": "preview" if dry_run else "cleaned",
        "dry_run": dry_run,
        "verdict": ("UNKNOWN" if target is not None and after + (planned if dry_run else 0) < target
                    else MECHANICAL_MAX_VERDICT.value),
        "run_dir": str(store.run_dir),
        "verified_final_artifacts": verified_final,
        "planned_delete": planned_rel,
        "deleted": deleted_rel,
        "kept_checkpoints": kept_rel,
        "reclaim_bytes": reclaim_bytes,
        "deleted_file_bytes": reclaimed_actual,
        "free_before_bytes": free,
        "free_after_bytes": after,
        "target_free_bytes": target,
        "projected_shortfall_bytes": max(0, target - free - planned) if target is not None else None,
        "remaining_shortfall_bytes": max(0, target - after) if target is not None else None,
    }

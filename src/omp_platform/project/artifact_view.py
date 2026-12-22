"""Read-only ArtifactView for single runs and Run DAG lineage inspection."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from omp_platform.security import PathSecurityError, resolve_confined_path
from omp_platform.store import RunStore, sha256_file
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

_STAGES = (
    "input",
    "setup",
    "solve/final",
    "solve/checkpoints",
    "solve/logs",
    "result",
)


class ArtifactView:
    """Read-only view over a run's SQLite artifact catalog, stage storage, and Run DAG lineage."""

    def __init__(self, run_dir: str | Path) -> None:
        self.run_dir = Path(run_dir).resolve()
        self.store = RunStore(self.run_dir)

    def list_artifacts(
        self,
        *,
        role: str | None = None,
        verify_hashes: bool = False,
    ) -> list[dict[str, Any]]:
        """List registered artifacts from `state.db` enriched with live disk presence and optional SHA-256 check."""
        items = self.store.list_artifacts()
        out: list[dict[str, Any]] = []
        for art in items:
            if role is not None and art.get("role") != role:
                continue
            rel = str(art["rel_path"]).replace("\\", "/")
            entry = dict(art)
            try:
                target = resolve_confined_path(self.run_dir / rel, [self.run_dir], must_exist=False)
                exists = target.is_file()
            except PathSecurityError:
                target = None
                exists = False
            entry["exists_on_disk"] = exists
            if verify_hashes:
                if exists and target is not None:
                    live_sha = sha256_file(target)
                    entry["live_sha256"] = live_sha
                    entry["hash_verified"] = live_sha == str(art["sha256"])
                else:
                    entry["live_sha256"] = None
                    entry["hash_verified"] = False
            out.append(entry)
        return out

    def get_stage_summary(self) -> dict[str, dict[str, int]]:
        """Summarize file counts and byte totals across the staged run directories."""
        summary: dict[str, dict[str, int]] = {}
        for stage in _STAGES:
            stage_dir = self.run_dir / stage
            if not stage_dir.is_dir():
                summary[stage] = {"file_count": 0, "total_bytes": 0}
                continue
            files = [p for p in stage_dir.rglob("*") if p.is_file()]
            summary[stage] = {
                "file_count": len(files),
                "total_bytes": sum(p.stat().st_size for p in files),
            }
        return summary

    def get_lineage(self, *, max_depth: int = 32) -> list[dict[str, Any]]:
        """Walk parent_run_id upward across sibling runs in `runs/` to build the Run DAG ancestor chain."""
        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        current_dir = self.run_dir
        runs_root = self.run_dir.parent

        for _ in range(max_depth):
            db = current_dir / ".evidence" / "state.db"
            if not db.is_file():
                break
            meta = RunStore(current_dir).get_run_meta(flush_projections=False)
            rid = str(meta["run_id"])
            if rid in visited:
                break
            visited.add(rid)
            chain.append(
                {
                    "run_id": rid,
                    "parent_run_id": meta.get("parent_run_id"),
                    "parent_checkpoint_sha256": meta.get("parent_checkpoint_sha256"),
                    "spec_sha256": meta.get("spec_sha256"),
                    "status": meta.get("status"),
                }
            )
            parent_id = meta.get("parent_run_id")
            if not parent_id:
                break
            try:
                next_dir = resolve_confined_path(runs_root / str(parent_id), [runs_root], must_exist=False)
            except PathSecurityError:
                break
            if not (next_dir / ".evidence" / "state.db").is_file():
                break
            current_dir = next_dir

        return chain

    def verify_final_integrity(self) -> dict[str, Any]:
        """Verify live SHA-256 hashes of all registered `solve/final/` artifacts."""
        all_arts = self.list_artifacts(verify_hashes=True)
        final_arts = [
            a for a in all_arts if str(a.get("rel_path", "")).replace("\\", "/").startswith("solve/final/")
        ]
        if not final_arts:
            return {
                "verdict": Verdict.UNKNOWN.value,
                "reason": "no_registered_final_artifacts",
                "checked_count": 0,
                "failed": [],
            }
        failed = [a["rel_path"] for a in final_arts if not a.get("hash_verified")]
        verdict = Verdict.FAIL if failed else MECHANICAL_MAX_VERDICT
        return {
            "verdict": verdict.value,
            "checked_count": len(final_arts),
            "failed": failed,
        }

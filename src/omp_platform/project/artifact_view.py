"""Read-only ArtifactView for single runs and Run DAG lineage inspection."""
from __future__ import annotations

import json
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

    def inspect(self, *, role: str | None = None, verify_hashes: bool = False) -> dict:
        from ..post.solve_evidence import setup_snapshot
        artifacts = self.list_artifacts(verify_hashes=verify_hashes)
        final = self._final_integrity(artifacts) if verify_hashes else self.verify_final_integrity()
        regional = None
        if verify_hashes and any(a['role'] == 'configured_case' for a in artifacts):
            regional = self._regional_snapshot(artifacts)
        if role is not None:
            artifacts = [a for a in artifacts if a.get('role') == role]
        result = dict(artifacts=artifacts, stages=self.get_stage_summary(), lineage=self.get_lineage(), final_integrity=final)
        if regional is not None:
            result['setup_snapshot'] = regional
        elif verify_hashes:
            result['setup_snapshot'] = (setup_snapshot(self.store) if final['verdict'] == MECHANICAL_MAX_VERDICT.value
                                        else dict(verdict=Verdict.UNKNOWN.value, reason='unverified_final_artifacts'))
        return result

    def _regional_snapshot(self, artifacts):
        anchor = self.store.verify_spec_snapshot_integrity()
        spec = anchor.get('spec') or {}
        initial = bool(spec.get('vof')) and spec.get('execution') == 'regional_solve'
        if (not anchor['ok'] or not anchor['anchored'] or (not initial and spec.get('execution') != 'regional_setup')
                or self.store.has_unresolved_transactions()):
            return dict(verdict=Verdict.UNKNOWN.value, reason='unverified_regional_run')
        tx = next((t for t in reversed(self.store.list_transactions())
                   if t['layer'] == 'solve' and t['status'] == 'committed'
                   and (not initial or json.loads(t['request_json']).get('patch') == {'initialize_vof': True})), None)
        if tx is None:
            return dict(verdict=Verdict.UNKNOWN.value, reason='no_committed_setup')
        path = f"setup/physics/{tx['tx_id']}/configured.cas.h5"
        case = next((a for a in artifacts if a['rel_path'] == path and a['role'] == 'configured_case'
                     and not a['pruned'] and a['producer'] == 'cfd_transaction'), None)
        observed = json.loads(tx['readback_json'] or '{}')
        request = json.loads(tx['request_json'])
        if (not case or not case['hash_verified'] or case['sha256'] != observed.get('configured_case_sha256')
                or request.get('snapshot_sha256') != anchor['snapshot_file_sha256']
                or request.get('patch') != ({'initialize_vof': True} if initial else {'regional_setup': True})
                or observed.get('source_sha256') != spec['source']['sha256']
                or not all(observed.get(k) is True for k in ('regional_topology_verified', 'regional_settings_verified',
                                                            'regional_case_reloaded'))
                or not observed.get('regional_topology') or not observed.get('regional_settings')):
            return dict(verdict=Verdict.UNKNOWN.value, reason='unverified_regional_case')
        if initial:
            evidence = observed.get('vof_initial') or {}
            audit = evidence.get('patch') or {}
            for ext, role in [('cas', 'initial_case'), ('dat', 'initial_data')]:
                rel = f"setup/physics/{tx['tx_id']}/initial.{ext}.h5"
                digest = observed.get(role + '_sha256')
                if (not digest or digest != audit.get(role.removeprefix('initial_') + '_sha256')
                        or not any(a['rel_path'] == rel and a['role'] == role and not a['pruned']
                                   and a['producer'] == 'cfd_transaction' and a['hash_verified']
                                   and a['sha256'] == digest for a in artifacts)):
                    return dict(verdict=Verdict.UNKNOWN.value, reason='unverified_vof_pair')
            if not all(observed.get(key) is True for key in ('zero_steps_verified', 'phase_assignment_verified',
                       'volume_fraction_patch_verified', 'phase_inventory_verified')):
                return dict(verdict=Verdict.UNKNOWN.value, reason='unverified_vof_initialization')
            from ..tx.vof_probe import probe_history
            return dict(status='ok', phase='vof_initialization_only', tx_id=tx['tx_id'],
                        diagnostics=probe_history(self.store, artifacts, tx['tx_id']),
                        session_cores=request.get('context', {}).get('session', {}).get('cores'),
                        qualified=False, configured_case_sha256=case['sha256'], vof_initial=evidence)
        return dict(status='ok', phase='regional_setup_only', tx_id=tx['tx_id'], case_sha256=case['sha256'],
                    topology=observed['regional_topology'], observed=observed['regional_settings'])

    def verify_final_integrity(self) -> dict[str, Any]:
        """Verify live SHA-256 hashes of all registered `solve/final/` artifacts."""
        return self._final_integrity(self.list_artifacts(verify_hashes=True))

    @staticmethod
    def _final_integrity(all_arts):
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

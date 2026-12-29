"""Read-only ArtifactView for single runs and Run DAG lineage inspection."""
from __future__ import annotations

import json
import os
import stat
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
        with self.store.read_snapshot() as view:
            items = view.list_artifacts()
        return self._disk_entries(items, role, verify_hashes)

    def _disk_entries(self, items, role, verify_hashes, *, facts=None):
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
                    live_sha = facts.file_digest(target, sha256_file) if facts else sha256_file(target)
                    entry["live_sha256"] = live_sha
                    entry['hash_verified'] = (not art['pruned'] and live_sha == str(art['sha256'])
                                              and target.stat().st_size == art['size_bytes'])
                else:
                    entry["live_sha256"] = None
                    entry["hash_verified"] = False
            out.append(entry)
        return out

    def get_stage_summary(self) -> dict[str, dict[str, int]]:
        """Summarize file counts and byte totals across the staged run directories."""
        summary: dict[str, dict[str, int]] = {}
        for stage in _STAGES:
            count = size = 0
            pending = [self.run_dir / stage]
            while pending:
                directory = resolve_confined_path(pending.pop(), [self.run_dir])
                if not directory.is_dir():
                    continue
                with os.scandir(directory) as entries:
                    for entry in entries:
                        info = entry.stat(follow_symlinks=False)
                        if (stat.S_ISLNK(info.st_mode)
                                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                            raise PathSecurityError("Linked stage entries are not permitted.")
                        if stat.S_ISDIR(info.st_mode):
                            pending.append(Path(entry.path))
                        elif stat.S_ISREG(info.st_mode):
                            count += 1
                            size += info.st_size
            summary[stage] = {"file_count": count, "total_bytes": size}
        return summary

    def get_lineage(self, *, max_depth: int = 32, current_meta=None) -> list[dict[str, Any]]:
        """Walk parent_run_id upward across sibling runs in `runs/` to build the Run DAG ancestor chain."""
        chain: list[dict[str, Any]] = []
        visited: set[str] = set()
        current_dir = self.run_dir
        runs_root = self.run_dir.parent

        for _ in range(max_depth):
            db = current_dir / ".evidence" / "state.db"
            if not db.is_file():
                break
            if current_meta is not None and current_dir == self.run_dir:
                meta = current_meta
            else:
                with RunStore(current_dir).read_snapshot() as view:
                    meta = view.get_run_meta(flush_projections=False)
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
        from ..post.assessment import assess_facts
        from ..post.facts import read_assessment_facts
        from ..post.solve_evidence import setup_snapshot
        stages = self.get_stage_summary()
        facts = read_assessment_facts(self.store, depth='full' if verify_hashes else 'summary',
                                      include_history=verify_hashes)
        artifacts = self._disk_entries(facts.artifacts, None, verify_hashes, facts=facts)
        final = (self._final_integrity(artifacts) if verify_hashes else
                 dict(verdict=Verdict.UNKNOWN.value, reason='hashes_unchecked', checked_count=0, failed=[]))
        self._origin(facts, final)
        regional = None
        if verify_hashes and any(a['role'] == 'configured_case' for a in artifacts):
            regional = self._regional_snapshot(artifacts, facts)
        if role is not None:
            artifacts = [a for a in artifacts if a.get('role') == role]
        result = dict(artifacts=artifacts, stages=stages,
                      lineage=self.get_lineage(current_meta=facts.meta), final_integrity=final)
        if regional is not None:
            result['setup_snapshot'] = regional
        elif verify_hashes:
            result['setup_snapshot'] = (setup_snapshot(facts) if final['verdict'] == MECHANICAL_MAX_VERDICT.value
                                        else dict(verdict=Verdict.UNKNOWN.value, reason='unverified_final_artifacts'))
        result['assessment'] = assess_facts(facts)
        if 'basis_changed' in result['assessment']['numerical'].get('blocked', []):
            # Preserve the observations, not a verification claim about a superseded snapshot.
            for entry in artifacts:
                entry['hash_verified'] = None
            final.update(verdict=Verdict.BLOCKED.value, reason='basis_changed', controlled=False, provenance='invalid')
            result.update(status='blocked', reason='basis_changed',
                          setup_snapshot=dict(verdict=Verdict.BLOCKED.value, reason='basis_changed'))
        return result

    @staticmethod
    def _origin(facts, final):
        """Keep the v1 integrity verdict scoped to registered bytes, never solver provenance."""
        from ..post.solve_evidence import verified_solution
        from ..store._publication import verified_group
        final.update(scope='registered_files', controlled=False, origin='unverified',
                     provenance='unchecked' if facts.depth == 'summary' else 'registration_only')
        if facts.depth == 'summary' or not final['checked_count']:
            return
        if final['failed']:
            final.update(provenance='invalid')
            return
        try:
            if verified_group(facts, 'external'):
                final.update(origin='external', provenance='published')
                return
            _, source = verified_solution(facts, verify_fields=True)
            group = verified_group(facts, 'solution', tx_id=source['tx_id'])
            final.update(controlled=True, origin='cfd_transaction',
                         provenance='published' if group else 'legacy_bound', tx_id=source['tx_id'])
        except (ValueError, OSError, TypeError, KeyError, IndexError) as exc:
            final['origin_reason'] = str(exc)
            if facts.has_unresolved_transactions() or any(t['layer'] == 'solve' for t in facts.transactions) or any(
                    k.startswith(('artifact_group:solution:', 'artifact_group:external')) for k in facts.publications):
                final['provenance'] = 'invalid'

    @staticmethod
    def _regional_snapshot(artifacts, facts):
        anchor = facts.anchor
        spec = facts.spec
        if (not anchor['ok'] or not anchor['anchored'] or spec.get('execution') != 'regional_setup'
                or facts.has_unresolved_transactions()):
            return dict(verdict=Verdict.UNKNOWN.value, reason='unverified_regional_run')
        tx = next((t for t in reversed(facts.transactions)
                   if t['layer'] == 'solve' and t['status'] == 'committed'), None)
        if tx is None or tx['outcome'] != 'committed':
            return dict(verdict=Verdict.UNKNOWN.value, reason='no_committed_setup')
        from ..store._publication import verified_group
        try:
            verified_group(facts, 'setup', tx_id=tx['tx_id'])
        except ValueError as exc:
            return dict(verdict=Verdict.UNKNOWN.value, reason=str(exc))
        path = f"setup/physics/{tx['tx_id']}/configured.cas.h5"
        case = next((a for a in artifacts if a['rel_path'] == path and a['role'] == 'configured_case'
                     and not a['pruned'] and a['producer'] == 'cfd_transaction'), None)
        observed = json.loads(tx['readback_json'] or '{}')
        request = json.loads(tx['request_json'])
        if (not case or not case['hash_verified'] or case['sha256'] != observed.get('configured_case_sha256')
                or request.get('snapshot_sha256') != anchor['snapshot_file_sha256']
                or request.get('patch') != {'regional_setup': True}
                or observed.get('source_sha256') != spec['source']['sha256']
                or not all(observed.get(k) is True for k in ('regional_topology_verified', 'regional_settings_verified',
                                                            'regional_case_reloaded'))
                or not observed.get('regional_topology') or not observed.get('regional_settings')):
            return dict(verdict=Verdict.UNKNOWN.value, reason='unverified_regional_case')
        return dict(status='ok', phase='regional_setup_only', tx_id=tx['tx_id'], case_sha256=case['sha256'],
                    topology=observed['regional_topology'], observed=observed['regional_settings'])

    def verify_final_integrity(self) -> dict[str, Any]:
        """Report byte integrity and controlled provenance separately on one read snapshot."""
        return self.inspect(verify_hashes=True)['final_integrity']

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

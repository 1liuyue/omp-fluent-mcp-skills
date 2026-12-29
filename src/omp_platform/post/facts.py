"""Detached read model for offline replay. No connection survives the collection step."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Literal

from ..security.paths import file_stamp, resolve_confined_path
from ..spec_identity import canonical_digest
from ..store import FINAL_SOLUTION_FILES, RunStore, RunStoreError

Depth = Literal['summary', 'full']
_REPORT = 'result/report.md'
_FIGURES = 'result/figures/'
_GROUP_DEPENDENCIES = {
    'solution': 'numerical', 'mesh': 'numerical', 'setup': 'numerical', 'external': 'numerical',
    'figures': 'report_content', 'report': 'delivery',
}


def _group_dependency(key):
    prefix, _, target = key.partition(':')
    return _GROUP_DEPENDENCIES.get(target.partition(':')[0]) if prefix == 'artifact_group' else None


def _dependency(rel):
    if rel == _REPORT:
        return 'delivery'
    if rel.startswith(_FIGURES):
        return 'report_content'
    return 'numerical'


def digest(value) -> str:
    return canonical_digest(value)


def _stamp(root, rel):
    try:
        return file_stamp(resolve_confined_path(root / rel, [root]))
    except (OSError, ValueError):
        return None


@dataclass(frozen=True)
class RunFacts:
    """Only the read operations used by the existing numerical and report replay code."""
    run_dir: Path
    depth: Depth
    meta: dict
    anchor: dict
    snapshot_pin: str | None
    job: dict | None
    transactions: list[dict]
    artifacts: list[dict]
    gates: list[dict]
    recovery: dict | None
    areas: dict | None
    decisions: list[dict]
    executors: frozenset[str]
    attempt: dict | None
    history: list[dict] | None
    stamps: dict
    task_scope: str | None
    publications: dict[str, dict] = field(default_factory=dict)
    file_digests: dict[Path, str] = field(default_factory=dict, repr=False)
    measurement_refs: set[str] = field(default_factory=set, repr=False)

    def file_digest(self, path, compute):
        """Reuse a real hash only inside this short-lived observation; recheck stamps before use."""
        if path not in self.file_digests:
            self.file_digests[path] = compute(path)
        return self.file_digests[path]

    @property
    def spec(self):
        return self.anchor.get('spec') or {}

    def get_run_meta(self, *, flush_projections=False):
        return self.meta

    def get_kv(self, key):
        return {'spec_snapshot_sha256': self.snapshot_pin, 'solve_job': self.job}[key]

    def list_artifacts(self):
        return self.artifacts

    def list_gates(self):
        return self.gates

    def list_transactions(self):
        return self.transactions

    def get_recovery_state(self):
        return self.recovery

    def get_boundary_areas(self):
        return self.areas

    def verify_spec_snapshot_integrity(self):
        return self.anchor

    def memory_history(self):
        if self.history is None:
            raise ValueError('report_history_not_captured')
        return self.history

    def has_unresolved_transactions(self):
        return [t for t in self.transactions if t['status'] in ('pending', 'unknown-interrupted')]

    def watch(self, rel, *, project=False):
        root = self.run_dir.parent.parent if project else self.run_dir
        if isinstance(rel, Path):
            rel = (rel.relative_to(root) if rel.is_absolute() else rel).as_posix()
        if self.depth == 'full' and (root, rel) not in self.stamps:
            self.stamps[root, rel] = _stamp(root, rel)

    def measurement_checkpoint(self, record):
        """Pin only checkpoints selected as measurements, before verifying their bytes."""
        from ..tx.segments import CHECKPOINT_SUFFIXES, checked_checkpoint

        stem = record['resume_ref'].removeprefix('pyfluent-ckpt-')
        for suffix in CHECKPOINT_SUFFIXES:
            self.watch('solve/checkpoints/' + stem + suffix)
        ref = checked_checkpoint(self.run_dir, record)
        self.measurement_refs.add(ref)
        return ref

    def binding(self):
        job = self.job or {}
        return {k: job.get(k) for k in ('job_id', 'preview_sha256', 'grant_id', 'state', 'generation', 'segment', 'detail')}

    def evidence_artifacts(self):
        """Only registered evidence, never everything sharing its parent directory."""
        return [a for a in self.artifacts
                if a['role'] in FINAL_SOLUTION_FILES or a['rel_path'] in FINAL_SOLUTION_FILES.values()
                or a['role'] in ('selected_mesh', 'mesh_binding', 'mesh_quality', 'native_mesh_check',
                                 'native_mesh_quality', 'native_mesh_ranges', 'configured_case')
                or a['rel_path'] == _REPORT
                or (a['rel_path'].startswith(_FIGURES) and a['role'].startswith('figure_'))]

    def basis(self, *, legacy=False):
        """Stable dependencies, not a clock or a claim that file hashes were checked."""
        fields, figures, reports = [], [], []
        for art in self.artifacts if legacy else self.evidence_artifacts():
            path = art['rel_path']
            row = tuple(art[k] for k in ('rel_path', 'role', 'sha256', 'size_bytes', 'producer', 'pruned'))
            if path == _REPORT:
                reports.append(row)
            elif path.startswith(_FIGURES):
                figures.append(row)
            elif not legacy or path.startswith(('solve/', 'setup/')):
                fields.append(row)
        if not legacy and self.publications:
            # Bind the current issuance, never the report to itself or to later decisions.
            groups = {'numerical': fields, 'report_content': figures, 'delivery': reports}
            for key, group in sorted(self.publications.items()):
                scope = _group_dependency(key)
                if scope:
                    groups[scope].append((key, group.get('publication_id'), group.get('error')))
        numerical = digest([1, self.meta['run_id'], self.meta['spec_sha256'], self.snapshot_pin,
                            self.anchor.get('snapshot_file_sha256'), self.anchor.get('input_manifest_sha256'),
                            self.binding(), self.transactions, self.areas, self.recovery, fields])
        content = digest([numerical, figures])
        return dict(numerical=numerical, report_content=content, delivery=digest([content, reports]))

    def changed_dependencies(self, store=None):
        """Compare a fresh read snapshot and watched files, not clocks or the events head."""
        changed = set()
        with (store or RunStore(self.run_dir)).read_snapshot() as view:
            other = read_assessment_facts(view)
            if self.measurement_refs:
                from ..tx.segments import require_retained_checkpoint

                # Retirement becomes effective at the intent commit, before the first unlink.
                with view._connect() as db:
                    try:
                        for ref in self.measurement_refs:
                            require_retained_checkpoint(db, ref)
                    except RunStoreError:
                        changed.add('numerical')
        if (self.meta['run_id'] != other.meta['run_id'] or self.meta['spec_sha256'] != other.meta['spec_sha256']
                or self.snapshot_pin != other.snapshot_pin or self.anchor != other.anchor):
            changed.update(('numerical', 'environment', 'inputs'))
        if self.transactions != other.transactions or self.binding() != other.binding():
            changed.update(('numerical', 'environment'))
        if self.recovery != other.recovery or self.areas != other.areas or self.task_scope != other.task_scope:
            changed.add('numerical')
        if self.executors != other.executors or self.gates != other.gates or self.decisions != other.decisions:
            changed.add('signoff')
        if self.attempt != other.attempt:
            changed.add('delivery')
        for key in self.publications.keys() | other.publications.keys():
            scope = _group_dependency(key)
            if scope and self.publications.get(key) != other.publications.get(key):
                changed.add(scope)
        old = {a['rel_path']: a for a in self.evidence_artifacts()}
        for art in other.evidence_artifacts():
            rel = art['rel_path']
            if old.pop(rel, None) != art:
                changed.add(_dependency(rel))
        changed.update(_dependency(rel) for rel in old)
        for (root, rel), stamp in self.stamps.items():
            if _stamp(root, rel) != stamp:
                if root == self.run_dir:
                    changed.add(_dependency(rel))
                else:
                    changed.add('inputs')
                    if 'mesh' in self.spec and rel == self.spec['source']['rel_path']:
                        changed.add('numerical')
        return changed

    def recheck(self, store=None, *, scope='signoff'):
        changed = self.changed_dependencies(store)
        if scope == 'report_content':
            changed.intersection_update(('numerical', 'report_content'))
        elif scope != 'signoff':
            raise ValueError('unknown_recheck_scope')
        return 'basis_changed' if changed else None


def read_assessment_facts(store: RunStore, *, depth: Depth = 'summary', include_history=False) -> RunFacts:
    from ..store._publication import read_publications

    if depth not in ('summary', 'full'):
        raise ValueError('unknown_verification_depth')
    with store.read_snapshot() as view:
        with view._connect() as db:
            publications = read_publications(db)
            decisions = [dict(seq=r['seq'], utc=r['utc'], gate_id=r['target'], detail=json.loads(r['detail_json']))
                         for r in db.execute("SELECT seq,utc,target,detail_json FROM events WHERE action='set_gate' "
                                             "AND json_extract(detail_json,'$.verdict') IN ('PASS','FAIL-ACCEPTED') ORDER BY seq")]
            attempt = db.execute("SELECT seq,status,detail_json FROM events WHERE phase='deliver' "
                                 "AND action='delivery_attempt' ORDER BY seq DESC LIMIT 1").fetchone()
            actors = {name.strip().casefold() for row in db.execute("SELECT proposed_by,grantor FROM grants")
                      for name in row if name}
        snapshot = view.get_kv('spec_snapshot_sha256')
        scope = None
        job = view.get_kv('solve_job')
        if job and job.get('worker'):
            actors.add(job['worker'].casefold())
        facts = RunFacts(store.run_dir, depth, view.get_run_meta(flush_projections=False),
                         view.verify_spec_snapshot_integrity(), snapshot,
                         job, view.list_transactions(), view.list_artifacts(), view.list_gates(),
                         view.get_recovery_state(), view.get_boundary_areas(), decisions, frozenset(actors),
                         dict(status=attempt['status'], detail=json.loads(attempt['detail_json'])) if attempt else None,
                         view.memory_history() if include_history else None, {}, scope, publications)
    if depth == 'full':
        # File metadata detects a race during independent SHA-256 replay, never replaces it.
        for art in facts.evidence_artifacts():
            rel = art['rel_path']
            if not art['pruned']:
                facts.watch(rel)
    return facts

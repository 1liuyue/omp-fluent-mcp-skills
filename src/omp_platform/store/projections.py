"""Read-only projection builders, tamper-evident event chain verification, and one-shot Run integrity audit."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from ..security.paths import atomic_write_text, resolve_confined_path
from ._schema import PROJECTION_SCHEMA_VERSION, RunStoreError, sha256_file

if TYPE_CHECKING:
    from .run_store import RunStore


_EVENTS = ".evidence/events.jsonl"


@dataclass
class _Projection:
    version: int
    meta: dict[str, Any]
    files: dict[str, str | None]  # Event lines stream directly to their sink.
    artifacts: list[dict[str, Any]]
    head: str | None
    event_count: int
    unresolved: list[dict[str, Any]]


def _version(conn: sqlite3.Connection) -> int:
    # Meaningful only on the SAME open connection across transactions.
    return conn.execute("PRAGMA data_version").fetchone()[0]


def _project_root(run_dir: Path) -> Path | None:
    root = run_dir.parent.parent
    if run_dir.parent.name == "runs" and (root / "project.json").is_file():
        return root
    return None


def _index_members(project: Path) -> dict[Path, tuple[int, int]]:
    from .run_store import RunStore

    members = {}
    pending_dirs: set[Path] = set()
    for child in sorted((project / "runs").iterdir()):
        if child.is_dir():
            db = resolve_confined_path(child / ".evidence/state.db", [project])
            if db.is_file():
                stat = db.stat()
                members[child] = stat.st_dev, stat.st_ino
                try:
                    with RunStore(child)._connect() as conn:
                        for (raw,) in conn.execute("SELECT value_json FROM run_kv WHERE key GLOB 'task_pending:*'"):
                            pdir = json.loads(raw).get("run_dir")
                            if pdir:
                                pending_dirs.add(Path(pdir).resolve())
                except (sqlite3.Error, ValueError, TypeError, OSError, RunStoreError):
                    continue
    if pending_dirs:
        members = {child: key for child, key in members.items() if child.resolve() not in pending_dirs}
    return members


def _index_row(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT run_id,parent_run_id,status,phase,decision,created_utc FROM run_meta WHERE id=1"
    ).fetchone()
    if row is None:
        raise RunStoreError("task_identity_unavailable")
    run, parent, status, phase, decision, created = row
    decision = str(decision).replace("|", "\\|")
    return f"| `{run}` | `{parent or '-'}` | `{status}` | `{phase}` | {decision} | `{created}` |"


@contextmanager
def _index_snapshot(project: Path):
    """Pin membership and each ledger's displayed fields, not unrelated event activity."""
    from .run_store import RunStore

    members = _index_members(project)
    lines = [
        "# Runs Index (Read-Only Projection)",
        "",
        "| run_id | parent_run_id | status | phase | decision | created_utc |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    with ExitStack() as stack:
        versions = []
        for child in members:
            view = stack.enter_context(RunStore(child).read_snapshot())
            conn = stack.enter_context(view._connect())
            line = _index_row(conn)
            versions.append((conn, _version(conn), line))
            conn.commit()  # Keep the version witness, release the read transaction.
            conn.execute("PRAGMA busy_timeout=0")
            lines.append(line)
        if not members:
            lines.append("| _(none)_ | - | - | - | - | - |")

        def current() -> bool:
            return members == _index_members(project) and all(
                _version(conn) == version or _index_row(conn) == line for conn, version, line in versions
            )

        yield "\n".join(lines) + "\n", current


def _publish_index(project: Path) -> Path | None:
    from ._coordination import execution_fence

    target = resolve_confined_path(project / "runs/INDEX.md", [project])
    target.parent.mkdir(parents=True, exist_ok=True)
    with _index_snapshot(project) as (text, current), TemporaryDirectory(dir=project, prefix=".index-") as tmp:
        staged = atomic_write_text(Path(tmp) / target.name, text)
        # Project Run births and other index publishers use this same short fence.
        with execution_fence():
            if not current():
                return None
            os.replace(staged, target)
    return target


class _ProjectionsMixin:
    """Export SQLite state.db into read-only run.json, manifest.json, events.jsonl, and README.md."""

    def export_projections(self, *, include_index: bool = True) -> bool:
        """Publish one snapshot, or discard it if another connection committed first."""
        if self._reader is not None:
            raise RunStoreError("read_only_snapshot")
        resolve_confined_path(self.db_path, [self.run_dir], must_exist=True)
        with self._connect() as conn:
            with TemporaryDirectory(dir=self.evidence_dir, prefix=".project-") as tmp:
                events = Path(tmp) / "events.jsonl"
                with events.open("wb") as stream:
                    snapshot = self._projection_snapshot(conn, stream.write)
                    stream.flush()
                    os.fsync(stream.fileno())
                replacements = []
                for rel, text in snapshot.files.items():
                    target = resolve_confined_path(self.run_dir / rel, [self.run_dir])
                    source = events if text is None else atomic_write_text(Path(tmp) / rel, text)
                    replacements.append((source, target))

                # Only the version check, four renames and acknowledgement hold
                # the SQLite writer slot. Close rolls back on any interruption.
                conn.execute("BEGIN IMMEDIATE")
                if _version(conn) != snapshot.version:
                    conn.rollback()
                    return False
                for source, target in replacements:
                    os.replace(source, target)
                conn.execute("UPDATE run_meta SET projection_dirty=0 WHERE id=1 AND projection_dirty<>0")
                conn.commit()

        project = _project_root(self.run_dir) if include_index else None
        return project is None or _publish_index(project) is not None

    def _projection_snapshot(self, conn: sqlite3.Connection, emit: Callable[[bytes], object]) -> _Projection:
        if not conn.in_transaction:
            conn.execute("BEGIN")
        version = _version(conn)
        view = self._read_view(conn)
        meta = view.get_run_meta(flush_projections=False)
        active_grant = conn.execute("SELECT * FROM grants WHERE status='active' ORDER BY rowid LIMIT 1").fetchone()
        gates = view.list_gates()
        tx_count = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
        unresolved = view.has_unresolved_transactions()
        artifacts = view.list_artifacts()
        events = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
        rec_row = (
            conn.execute("SELECT * FROM recovery_state WHERE id = 1").fetchone()
            if self._table_exists(conn, "recovery_state")
            else None
        )
        kv_rows = (
            conn.execute("""SELECT key, value_json FROM run_kv
                            WHERE key IN ('spec_snapshot_sha256','solve_job','boundary_areas','solver_mode')""").fetchall()
            if self._table_exists(conn, "run_kv")
            else []
        )
        conn.commit()

        if active_grant is not None:
            active_grant = dict(active_grant)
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
            "ir_schema_version": meta.get("ir_schema_version"),
            "mutation_tier": meta.get("mutation_tier"),
            "host_fingerprint": meta.get("host_fingerprint"),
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
            "transaction_count": tx_count,
            "solve_job": kv_map.get("solve_job"),
            "unresolved_transactions": [t["tx_id"] for t in unresolved],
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
        head_hash = _emit_chain(events, emit)
        run_doc["events_head_sha256"] = head_hash
        readme_lines = [
            f"# Run: {meta['run_id']}",
            "",
            f"- **Decision**: {meta['decision']}",
            f"- **Phase**: `{meta['phase']}`",
            f"- **Active Grant**: `{active_grant['scope']}` by `{active_grant['grantor']}`"
            if active_grant
            else "- **Active Grant**: `none` (no active execution interval)",
            f"- **Transactions**: {tx_count} (unresolved: {len(unresolved)})",
            f"- **Registered Artifacts**: {len(artifacts)}",
            "",
            "> Read-only projection generated from `.evidence/state.db`.",
            "",
        ]

        files = {
            "run.json": json.dumps(run_doc, ensure_ascii=False, indent=2) + "\n",
            "manifest.json": json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n",
            _EVENTS: None,
            "README.md": "\n".join(readme_lines),
        }
        return _Projection(version, meta, files, artifacts, head_hash, len(events), unresolved)


def _emit_chain(events, emit: Callable[[bytes], object]) -> str | None:
    prev_hash = "0" * 64
    for e in events:
        payload = {
            "seq": e["seq"],
            "utc": e["utc"],
            "phase": e["phase"],
            "action": e["action"],
            "target": e["target"],
            "mutating": bool(e["mutating"]),
            "status": e["status"],
            "detail": json.loads(e["detail_json"]),
            "prev_event_sha256": prev_hash,
        }
        ev_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        payload["event_sha256"] = ev_hash
        prev_hash = ev_hash
        emit((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
    return prev_hash if events else None


def verify_event_chain(
    events_jsonl_path: str | Path,
    *,
    expected_head_sha256: str | None = None,
) -> dict[str, Any]:
    """Verify tamper-evident SHA-256 hash chain (and optional head anchor against truncation) over `events.jsonl`."""
    path = Path(events_jsonl_path).resolve()
    if not path.is_file():
        return {"ok": False, "reason": "events_file_missing", "count": 0, "head_sha256": None}
    prev_hash = "0" * 64
    count = 0
    for idx, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not raw_line.strip():
            continue
        try:
            row = json.loads(raw_line)
        except json.JSONDecodeError:
            return {"ok": False, "reason": "invalid_json", "broken_line": idx, "count": count, "head_sha256": None}
        if not isinstance(row, dict) or "event_sha256" not in row or "prev_event_sha256" not in row:
            return {"ok": False, "reason": "missing_chain_fields", "broken_line": idx, "count": count, "head_sha256": None}
        if row["prev_event_sha256"] != prev_hash:
            return {
                "ok": False,
                "reason": "prev_hash_mismatch",
                "broken_line": idx,
                "broken_seq": row.get("seq"),
                "count": count,
                "head_sha256": None,
            }
        claimed = str(row["event_sha256"])
        body = {k: v for k, v in row.items() if k != "event_sha256"}
        expected = hashlib.sha256(
            json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        if claimed != expected:
            return {
                "ok": False,
                "reason": "event_hash_mismatch",
                "broken_line": idx,
                "broken_seq": row.get("seq"),
                "count": count,
                "head_sha256": None,
            }
        prev_hash = claimed
        count += 1
    head = prev_hash if count else None
    if expected_head_sha256 is not None and head != expected_head_sha256:
        return {
            "ok": False,
            "reason": "head_hash_mismatch",
            "count": count,
            "head_sha256": head,
            "expected_head_sha256": expected_head_sha256,
        }
    return {"ok": True, "reason": "chain_verified", "count": count, "head_sha256": head}


def _compare_projection(root: Path, rel: str, digest: str) -> dict[str, Any] | None:
    issue = {"check": "projection", "rel_path": rel}
    try:
        path = resolve_confined_path(root / rel, [root])
        if not path.is_file():
            return dict(issue, reason="missing_file")
        actual = sha256_file(path)
    except (ValueError, OSError):
        return dict(issue, reason="unreadable_or_unsafe")
    if actual != digest:
        return dict(issue, reason="projection_content_mismatch", expected=digest, actual=actual)
    return None


def _event_result(issue: dict | None, head: str | None, count: int) -> dict[str, Any]:
    if issue:
        reason = "events_file_missing" if issue["reason"] == "missing_file" else issue["reason"]
        return dict(ok=False, reason=reason, count=0, head_sha256=None, expected_head_sha256=head)
    return dict(ok=True, reason="chain_verified", count=count, head_sha256=head)


def audit_projected_events(store: RunStore) -> dict[str, Any]:
    """Check the exact event projection against SQLite, not an editable run.json."""
    with store.read_snapshot() as view, view._connect() as conn:
        events = conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
    digest = hashlib.sha256()
    head = _emit_chain(events, digest.update)
    issue = _compare_projection(store.run_dir, _EVENTS, digest.hexdigest())
    return _event_result(issue, head, len(events))


def _audit_projections(store: RunStore) -> tuple[_Projection, list[dict[str, Any]], dict[str, Any]]:
    issues = []
    with store.read_snapshot() as view, view._connect() as conn:
        event_digest = hashlib.sha256()
        snapshot = store._projection_snapshot(conn, event_digest.update)
        from ._publication import read_publications
        from ._publish_files import PENDING
        if view.get_kv(PENDING) is not None:
            issues.append(dict(check='publication', reason='publication_pending'))
        for key, group in read_publications(conn).items():
            if group.get('error'):
                issues.append(dict(check='publication', target=key, reason=group['error']))
        if snapshot.meta["projection_dirty"]:
            issues.append({"check": "projection", "reason": "projection_dirty"})
        for rel, text in snapshot.files.items():
            digest = event_digest.hexdigest() if text is None else hashlib.sha256(text.encode("utf-8")).hexdigest()
            issue = _compare_projection(store.run_dir, rel, digest)
            if issue:
                issues.append(issue)
            if rel == _EVENTS:
                event_check = _event_result(issue, snapshot.head, snapshot.event_count)
        project = _project_root(store.run_dir)
        if project is not None:
            try:
                with _index_snapshot(project) as (text, current):
                    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
                    issue = _compare_projection(project, "runs/INDEX.md", digest)
                    if issue:
                        issues.append(issue)
                    if not current():
                        issues.append(dict(check="projection", rel_path="runs/INDEX.md", reason="basis_changed"))
            except (RunStoreError, ValueError, sqlite3.Error, OSError):
                issues.append(dict(check="projection", rel_path="runs/INDEX.md", reason="index_basis_unavailable"))
        if _version(conn) != snapshot.version:
            issues.append({"check": "projection", "reason": "basis_changed"})
    return snapshot, issues, event_check


def audit_run_integrity(run_dir: str | Path) -> dict[str, Any]:
    """One-shot read-only forensic integrity audit of a Run directory."""
    from ..post.report import check_report_sync
    from ..security import PathSecurityError, resolve_confined_path
    from .run_store import RunStore

    store = RunStore(run_dir)
    snapshot, projection_issues, event_check = _audit_projections(store)
    meta = snapshot.meta
    issues = list(projection_issues)

    spec_check = store.verify_spec_snapshot_integrity()
    if store.get_kv("spec_snapshot_sha256") and not spec_check.get("ok"):
        issues.append({"check": "spec_snapshot", "reason": spec_check.get("reason", "spec_integrity_failed")})

    artifact_mismatches: list[dict[str, Any]] = []
    artifacts = snapshot.artifacts
    for art in artifacts:
        if art.get("pruned"):
            continue
        try:
            p = resolve_confined_path(store.run_dir / art["rel_path"], [store.run_dir])
        except PathSecurityError:
            artifact_mismatches.append({"rel_path": art["rel_path"], "reason": "path_escape_blocked"})
            continue
        if not p.is_file():
            artifact_mismatches.append({"rel_path": art["rel_path"], "reason": "missing_file"})
            continue
        actual_sha = sha256_file(p)
        if actual_sha != art["sha256"]:
            artifact_mismatches.append(
                {"rel_path": art["rel_path"], "reason": "sha256_mismatch", "expected": art["sha256"], "actual": actual_sha}
            )
    if artifact_mismatches:
        issues.append({"check": "artifacts", "reason": "artifact_integrity_failed", "count": len(artifact_mismatches)})

    unresolved = snapshot.unresolved
    if unresolved:
        issues.append({"check": "transactions", "reason": "unresolved_transactions_present"})

    report_check: dict[str, Any] | None = None
    if (store.run_dir / "result" / "report.md").is_file():
        report_check = check_report_sync(store.run_dir)
        if report_check.get("status") != "ok":
            issues.append({"check": "report_sync", "reason": "report_stale_or_drifted"})

    return {
        "ok": not issues,
        "status": "ok" if not issues else "failed",
        "run_id": meta["run_id"],
        "run_dir": str(store.run_dir),
        "issue_count": len(issues),
        "issues": issues,
        "spec_snapshot": {"ok": bool(spec_check.get("ok")), "reason": spec_check.get("reason")},
        "projections": {"ok": not projection_issues, "dirty": bool(meta["projection_dirty"]), "issues": projection_issues},
        "event_chain": event_check,
        "artifacts_checked": sum(1 for a in artifacts if not a.get("pruned")),
        "artifact_mismatches": artifact_mismatches,
        "unresolved_transactions": unresolved,
        "report_sync": report_check,
    }


def _fluent_suffix(path: Path, default: str) -> str:
    low = path.name.lower()
    for ext in (".cas.h5", ".dat.h5", ".cas.gz", ".dat.gz", ".cas", ".dat"):
        if low.endswith(ext):
            return ext
    return default


def ingest_external_run(
    run_dir: str | Path,
    *,
    cas_path: str | Path,
    dat_path: str | Path | None = None,
    trn_path: str | Path | None = None,
    decision: str = "Ingested external Fluent run into RunStore audit chain",
    producer: str = "external-script",
) -> dict[str, Any]:
    """Register external/custom-script Fluent outputs into RunStore with SHA-256 provenance and audit."""
    import shutil
    from ..post.trn_parser import parse_fluent_trn
    from .run_store import RunStore

    if not producer.strip() or producer.strip().casefold() == "cfd_transaction":
        raise RunStoreError("reserved_producer")
    def _confine_external(raw: str | Path, label: str) -> Path:
        raw_p = Path(raw)
        if not raw_p.is_absolute():
            raw_p = raw_p.absolute()
        try:
            return resolve_confined_path(raw_p, [raw_p.parent], must_exist=True)
        except FileNotFoundError:
            raise FileNotFoundError(f"{label} file not found: {raw_p}") from None

    cas = _confine_external(cas_path, "Case")
    dat = _confine_external(dat_path, "Data") if dat_path is not None else None
    trn = _confine_external(trn_path, "Transcript") if trn_path is not None else None

    rdir = Path(run_dir).resolve()
    if any(part.casefold() == "inputs" for part in rdir.parts):
        raise RunStoreError("immutable_inputs")
    resolve_confined_path(Path(run_dir).absolute(), [Path(run_dir).absolute().parent])
    from ._coordination import execution_fence
    from ._publication import Publication
    from ._publish_files import publication_lock
    store = RunStore(rdir)
    resolve_confined_path(store.db_path, [rdir])
    with execution_fence():
        if not store.db_path.is_file():
            store.init_run(run_id=rdir.name, decision=decision)
    if (store.get_kv('spec_snapshot_sha256') or store.get_kv('solve_job')
            or store.has_activated_grant() or store.list_transactions()):
        raise RunStoreError('controlled_run_requires_separate_external_import')
    final_dir = resolve_confined_path(rdir / "solve" / "final", [rdir])
    files = [(cas, f"final{_fluent_suffix(cas, '.cas.h5')}", "final_case")]
    if dat is not None:
        files.append((dat, f"final{_fluent_suffix(dat, '.dat.h5')}", "final_data"))
    if trn is not None:
        files.append((trn, "final.trn", "transcript"))
    if not files[0][1].startswith('final.cas') or dat and not files[1][1].startswith('final.dat'):
        raise RunStoreError('external_case_data_role_mismatch')
    trn_summary = None
    with Publication(store, 'external', producer) as pub:
        for src, name, role in files:
            dst = final_dir / name
            rel = 'solve/final/' + name
            candidate = src
            if src != dst:
                candidate = pub.stage / name
                with src.open('rb') as original, candidate.open('xb') as output:
                    shutil.copyfileobj(original, output)
            if role == 'transcript':
                trn_summary = parse_fluent_trn(candidate)
            pub.add(rel, role, path=candidate)
        registered = pub.commit(action='ingest_external_run', target=rdir.name,
                                detail={'producer': producer, 'artifacts': [a['rel_path'] for a in pub.files],
                                        'decision': decision})
    # A concurrent idempotent import must not replace files opened by this audit on Windows.
    with publication_lock(store):
        store.export_projections(include_index=True)
        audit = audit_run_integrity(rdir)
    return {
        "status": "ok" if audit["ok"] else "failed",
        "ok": audit["ok"],
        "run_dir": str(rdir),
        "artifacts": registered,
        "origin": "external",
        "transcript_summary": trn_summary,
        "audit": audit,
    }

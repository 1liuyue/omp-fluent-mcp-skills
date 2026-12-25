"""Read-only projection builders, tamper-evident event chain verification, and one-shot Run integrity audit."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..security.paths import atomic_write_text
from ._schema import PROJECTION_SCHEMA_VERSION

if TYPE_CHECKING:
    from .run_store import RunStore


class _ProjectionsMixin:
    """Export SQLite state.db into read-only run.json, manifest.json, events.jsonl, and README.md."""

    def export_projections(self) -> None:
        """Deterministically project SQLite state into read-only human/tool files."""
        with self._connect(write=False) as conn:
            meta = dict(conn.execute("SELECT * FROM run_meta WHERE id = 1").fetchone())
            grants = [dict(r) for r in conn.execute("SELECT * FROM grants ORDER BY rowid ASC").fetchall()]
            gates = [dict(r) for r in conn.execute("SELECT * FROM gates ORDER BY gate_id ASC").fetchall()]
            txs = conn.execute("SELECT tx_id,status FROM transactions ORDER BY rowid ASC").fetchall()
            artifacts = [dict(r) for r in conn.execute("SELECT * FROM artifacts ORDER BY artifact_id ASC").fetchall()]
            events = [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY seq ASC").fetchall()]
            rec_row = (
                conn.execute("SELECT * FROM recovery_state WHERE id = 1").fetchone()
                if self._table_exists(conn, "recovery_state")
                else None
            )
            kv_rows = (
                conn.execute("SELECT key, value_json FROM run_kv ORDER BY key ASC").fetchall()
                if self._table_exists(conn, "run_kv")
                else []
            )

        active_grant = next((g for g in grants if g["status"] == "active"), None)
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
            "transaction_count": len(txs),
            "solve_job": kv_map.get("solve_job"),
            "unresolved_transactions": [
                t["tx_id"] for t in txs if t["status"] in {"pending", "unknown-interrupted"}
            ],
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
        events_lines, head_hash = build_chained_events_jsonl(events)
        run_doc["events_head_sha256"] = head_hash
        readme_lines = [
            f"# Run: {meta['run_id']}",
            "",
            f"- **Decision**: {meta['decision']}",
            f"- **Phase**: `{meta['phase']}`",
            f"- **Active Grant**: `{active_grant['scope']}` by `{active_grant['grantor']}`"
            if active_grant
            else "- **Active Grant**: `none` (writes blocked until out-of-band approval)",
            f"- **Transactions**: {len(txs)} (unresolved: {len(run_doc['unresolved_transactions'])})",
            f"- **Registered Artifacts**: {len(artifacts)}",
            "",
            "> Read-only projection generated from `.evidence/state.db`.",
            "",
        ]

        atomic_write_text(self.run_dir / "run.json", json.dumps(run_doc, ensure_ascii=False, indent=2) + "\n")
        atomic_write_text(
            self.run_dir / "manifest.json", json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n"
        )
        atomic_write_text(self.evidence_dir / "events.jsonl", events_lines)
        atomic_write_text(self.run_dir / "README.md", "\n".join(readme_lines))

        with self._connect(write=True) as conn:
            conn.execute("UPDATE run_meta SET projection_dirty = 0 WHERE id = 1")


def build_chained_events_jsonl(events: list[dict[str, Any]]) -> tuple[str, str | None]:
    """Serialize SQLite event rows into a SHA-256 chained JSONL string and return (text, head_sha256)."""
    chained_lines: list[str] = []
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
        chained_lines.append(json.dumps(payload, ensure_ascii=False) + "\n")
    return "".join(chained_lines), (prev_hash if events else None)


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


def audit_run_integrity(run_dir: str | Path) -> dict[str, Any]:
    """One-shot read-only forensic integrity audit of a Run directory."""
    from ..post.report import check_report_sync
    from ..security import PathSecurityError, resolve_confined_path
    from .run_store import RunStore, sha256_file

    store = RunStore(run_dir)
    meta = store.get_run_meta(flush_projections=False)
    issues: list[dict[str, Any]] = []

    spec_check = store.verify_spec_snapshot_integrity()
    if store.get_kv("spec_snapshot_sha256") and not spec_check.get("ok"):
        issues.append({"check": "spec_snapshot", "reason": spec_check.get("reason", "spec_integrity_failed")})

    events_path = store.evidence_dir / "events.jsonl"
    expected_head: str | None = None
    run_json = store.run_dir / "run.json"
    if run_json.is_file():
        try:
            expected_head = json.loads(run_json.read_text(encoding="utf-8")).get("events_head_sha256")
        except ValueError:
            issues.append({"check": "run_json", "reason": "invalid_json"})
    event_check = verify_event_chain(events_path, expected_head_sha256=expected_head)
    if not event_check.get("ok"):
        issues.append({"check": "event_chain", "reason": event_check.get("reason")})

    artifact_mismatches: list[dict[str, Any]] = []
    artifacts = store.list_artifacts()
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

    unresolved = store.has_unresolved_transactions()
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

    cas = Path(cas_path).resolve()
    if not cas.is_file():
        raise FileNotFoundError(f"Case file not found: {cas}")
    dat = Path(dat_path).resolve() if dat_path is not None else None
    if dat is not None and not dat.is_file():
        raise FileNotFoundError(f"Data file not found: {dat}")
    trn = Path(trn_path).resolve() if trn_path is not None else None
    if trn is not None and not trn.is_file():
        raise FileNotFoundError(f"Transcript file not found: {trn}")

    rdir = Path(run_dir).resolve()
    store = RunStore(rdir)
    if not store.db_path.is_file():
        store.init_run(run_id=rdir.name, decision=decision)

    final_dir = rdir / "solve" / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    registered: list[dict[str, Any]] = []

    def _copy_and_register(src: Path, dest_name: str, role: str) -> dict[str, Any]:
        dst = final_dir / dest_name
        if src != dst.resolve():
            shutil.copy2(src, dst)
        return store.register_artifact(path=dst, role=role, producer=producer)

    cas_name = f"final{_fluent_suffix(cas, '.cas.h5')}"
    registered.append(_copy_and_register(cas, cas_name, "final_case"))
    if dat is not None:
        dat_name = f"final{_fluent_suffix(dat, '.dat.h5')}"
        registered.append(_copy_and_register(dat, dat_name, "final_data"))
    trn_summary: dict[str, Any] | None = None
    if trn is not None:
        registered.append(_copy_and_register(trn, "final.trn", "transcript"))
        trn_summary = parse_fluent_trn(trn)

    store.append_event(
        phase="deliver",
        action="ingest_external_run",
        target=rdir.name,
        mutating=True,
        status="ok",
        detail={"producer": producer, "artifacts": [r["rel_path"] for r in registered], "decision": decision},
    )
    audit = audit_run_integrity(rdir)
    return {
        "status": "ok" if audit["ok"] else "failed",
        "ok": audit["ok"],
        "run_dir": str(rdir),
        "artifacts": registered,
        "transcript_summary": trn_summary,
        "audit": audit,
    }

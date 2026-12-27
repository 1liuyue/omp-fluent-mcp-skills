"""Saga transaction and solve-job state machine mixin for RunStore."""
from __future__ import annotations

import json
import os
import secrets
import time
from typing import Any

import psutil

from ..verdicts import Verdict
from ._schema import RunStoreError, utc_now


class _TransactionsMixin:
    """Saga transactions, worker leases, and solve-job transitions."""

    def has_unresolved_transactions(self) -> list[dict[str, Any]]:
        with self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT tx_id, idempotency_key, status, updated_utc FROM transactions "
                "WHERE status IN ('pending', 'unknown-interrupted')"
            ).fetchall()
            return [dict(r) for r in rows]

    def heartbeat(self, worker: str, *, observation: dict | None = None) -> dict:
        """Renew only a live lease. Observations and the corresponding progress pointer are atomic."""
        with self._connect(write=True) as conn:
            job = json.loads(conn.execute("SELECT value_json FROM run_kv WHERE key='solve_job'").fetchone()[0])
            if (
                job.get("worker") != worker
                or job["state"] not in ("running", "paused", "interrupting")
                or job["lease_until"] <= time.time()
            ):
                raise RunStoreError("lost_worker_lease")
            now = utc_now()
            job.update(heartbeat_utc=now, lease_until=time.time() + 30)
            if observation is not None:
                job["latest"] = observation
                conn.execute(
                    "INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                    "VALUES (?, 'solve', 'sample', ?, 0, ?, ?)",
                    (now, job["job_id"], observation["decision"], json.dumps(observation, allow_nan=False)),
                )
            conn.execute("UPDATE run_kv SET value_json=?,updated_utc=? WHERE key='solve_job'", (json.dumps(job), now))
            return job

    def transition_solve_job(
        self,
        job_id: str,
        action: str,
        *,
        grant_id: str = "",
        preview_sha256: str = "",
        worker: str = "",
        detail: str = "",
    ) -> dict[str, Any]:
        """Single durable job per frozen Run. No external call or automatic takeover under this lock."""
        required = {"solve"}
        if action in {"submit", "claim", "retry", "resume"}:
            from ..tx.permissions import required_solve_actions
            integrity = self.verify_spec_snapshot_integrity()
            if not integrity["ok"]:
                raise RunStoreError("Invalid solve specification")
            required.update(required_solve_actions(integrity.get("spec") or {}, delivery=True))
        now = utc_now()
        with self._connect(write=True) as conn:
            row = conn.execute("SELECT value_json FROM run_kv WHERE key='solve_job'").fetchone()
            job = json.loads(row[0]) if row else None
            if action == "submit" and job:
                if job["job_id"] != job_id or job["preview_sha256"] != preview_sha256:
                    raise RunStoreError("A different job already owns this Run")
                return job
            if action != "submit" and (not job or job["job_id"] != job_id):
                raise RunStoreError("No matching job")
            if action in {"submit", "claim", "pause", "resume", "retry"}:
                grant = conn.execute("SELECT grant_id,scope,allow_actions_json FROM grants WHERE status='active'").fetchone()
                expected = grant_id if action == "submit" else job["grant_id"]
                if (
                    not grant
                    or grant["grant_id"] != expected
                    or grant["scope"] == "read-only"
                    or not required.issubset(json.loads(grant["allow_actions_json"]))
                ):
                    raise RunStoreError("Missing or changed solve grant")
                if action in {"submit", "claim", "resume"}:
                    interrupted = conn.execute(
                        "SELECT status FROM transactions WHERE status IN ('pending','unknown-interrupted')"
                    ).fetchall()
                    if any(t["status"] != "pending" or action != "resume" or not job.get("worker") for t in interrupted):
                        raise RunStoreError("Run has unresolved solver work")
                    if action in {"submit", "claim"} and conn.execute(
                        "SELECT 1 FROM transactions WHERE layer='solve' AND status='committed'"
                    ).fetchone():
                        if action != "claim" or not job.get("resume_tx"):
                            raise RunStoreError("Run has already committed solver work")
            if action == "submit":
                if not preview_sha256 or not job_id:
                    raise RunStoreError("Missing job preview or identifier")
                job = {
                    "job_id": job_id,
                    "grant_id": grant_id,
                    "preview_sha256": preview_sha256,
                    "state": "queued",
                    "created_utc": now,
                }
            elif action == "retry" and not conn.execute("SELECT 1 FROM transactions WHERE layer='solve'").fetchone():
                if (
                    job["state"] != "blocked"
                    or not job.get("worker")
                    or job.get("last_committed_tx")
                    or job.get("detail") in ("worker_lost_no_replay", "operator_interrupt", "worker_interrupted")
                    or job.get("latest")
                    or job["preview_sha256"] != preview_sha256
                    or conn.execute("SELECT 1 FROM transactions WHERE status IN ('pending','unknown-interrupted')").fetchone()
                    or conn.execute("SELECT 1 FROM recovery_state WHERE halted=1").fetchone()
                ):
                    raise RunStoreError("Preflight retry requires an unchanged, never-started solver plan")
                try:
                    if psutil.Process(job["pid"]).create_time() == job["process_start"]:
                        raise RunStoreError("Previous worker is still alive")
                except psutil.NoSuchProcess:
                    pass
                job.update(state="queued", detail="explicit_preflight_retry")
                job.pop("worker")
            elif action == "retry" and job.get("last_committed_tx"):
                tx = conn.execute("SELECT * FROM transactions ORDER BY rowid DESC LIMIT 1").fetchone()
                prev = conn.execute("SELECT * FROM transactions WHERE status='committed' ORDER BY rowid DESC LIMIT 1").fetchone()
                if (
                    job["state"] != "blocked"
                    or job["preview_sha256"] != preview_sha256
                    or not prev
                    or prev["tx_id"] != job["last_committed_tx"]
                    or prev["preview_sha256"] != preview_sha256
                    or not tx["idempotency_key"].startswith(job_id + ":part:")
                    or tx["resolution"]
                    or tx["status"] != "rolled_back"
                    or tx["preview_sha256"] != preview_sha256
                    or tx["checkpoint_ref"] != job["checkpoint"]
                    or not json.loads(prev["readback_json"])["restartable"]
                    or json.loads(prev["readback_json"])["resume_ref"] != tx["checkpoint_ref"]
                    or conn.execute("SELECT 1 FROM recovery_state WHERE halted=1").fetchone()
                ):
                    raise RunStoreError("Retry requires a verified rollback to the last committed identical plan")
                job.update(
                    state="queued",
                    resume_tx=prev["tx_id"],
                    detail="explicit_segment_retry",
                    elapsed_s=max(job["elapsed_s"], job.get("latest", {}).get("elapsed_s", 0)),
                )
                job.pop("worker", None)
            elif action == "retry":
                tx = conn.execute(
                    "SELECT * FROM transactions WHERE idempotency_key=? OR idempotency_key=?",
                    (job_id, job_id + ":part:0"),
                ).fetchone()
                if (
                    job["state"] != "blocked"
                    or preview_sha256 != job["preview_sha256"]
                    or not tx
                    or tx["status"] != "rolled_back"
                    or tx["resolution"]
                    or tx["checkpoint_ref"] != "empty-owned:" + tx["tx_id"]
                    or conn.execute("SELECT 1 FROM transactions WHERE status!='rolled_back'").fetchone()
                    or conn.execute("SELECT 1 FROM recovery_state WHERE halted=1").fetchone()
                ):
                    raise RunStoreError("Retry requires verified empty baseline and unchanged plan")
                job = dict(
                    job_id=job_id.split(":")[0] + ":" + tx["tx_id"],
                    generation=job["generation"],
                    grant_id=job["grant_id"],
                    preview_sha256=preview_sha256,
                    created_utc=now,
                    state="queued",
                )
            elif action == "claim":
                if not worker or job["state"] != "queued":
                    raise RunStoreError("Job already claimed or terminal; do not replay")
                job.update(
                    state="running",
                    worker=worker,
                    pid=os.getpid(),
                    process_start=psutil.Process().create_time(),
                    generation=job.get("generation", 0) + 1,
                    heartbeat_utc=now,
                    lease_until=time.time() + 30,
                )
            elif action == "resume" and job["state"] == "resumable":
                if conn.execute("SELECT 1 FROM recovery_state WHERE halted=1").fetchone():
                    raise RunStoreError("recovery_halted")
                job.update(state="queued", detail="explicit_checkpoint_resume")
            elif action in {"pause", "resume", "interrupt"}:
                if job["state"] not in ("paused", "running", "queued"):
                    raise RunStoreError("No controllable job")
                if action == "interrupt":
                    job.update(state="interrupting" if job.get("worker") else "blocked", detail="operator_interrupt")
                elif action == "resume" and job["state"] == "paused":
                    job.update(state="running" if job.get("worker") else "queued")
                elif action == "pause" and job["state"] != "paused":
                    job.update(state="paused")
                else:
                    raise RunStoreError("Invalid pause/resume transition")
            elif action == "reconcile":
                if not job.get("worker") or job["state"] not in ("running", "paused", "interrupting"):
                    raise RunStoreError("No leased job")
                try:
                    if psutil.Process(job["pid"]).create_time() == job["process_start"]:
                        raise RunStoreError("Live owner; never take over on timeout alone")
                except psutil.NoSuchProcess:
                    pass
                tx = conn.execute("SELECT * FROM transactions ORDER BY rowid DESC LIMIT 1").fetchone()
                if tx and tx["status"] in ("pending", "unknown-interrupted"):
                    conn.execute(
                        "UPDATE transactions SET status='unknown-interrupted', updated_utc=? WHERE tx_id=?",
                        (now, tx["tx_id"]),
                    )
                    conn.execute(
                        "UPDATE gates SET verdict=?,reason='worker_lost',updated_utc=? WHERE gate_id='solve_integrity'",
                        (Verdict.BLOCKED.value, now),
                    )
                    job.update(state="unknown-interrupted", detail="worker_lost_during_transaction", tx_id=tx["tx_id"])
                elif (
                    tx
                    and tx["status"] == "committed"
                    and tx["preview_sha256"] == job["preview_sha256"]
                    and tx["idempotency_key"] == job_id
                ):
                    job.update(state="completed", detail=tx["tx_id"], reconciled=True)
                elif (
                    tx
                    and tx["status"] == "committed"
                    and tx["preview_sha256"] == job["preview_sha256"]
                    and tx["idempotency_key"].startswith(job_id + ":part:")
                    and job["state"] != "interrupting"
                    and json.loads(tx["readback_json"]).get("restartable") is True
                ):
                    job.update(state="resumable", resume_tx=tx["tx_id"], detail="worker_lost_between_segments")
                    job.pop("worker")
                else:
                    job.update(state="blocked", detail="worker_lost_no_replay")
            elif action in {"completed", "blocked", "unknown-interrupted"}:
                if job["state"] not in ("running", "paused", "interrupting") or job.get("worker") != worker or not worker:
                    raise RunStoreError("Not the owning worker")
                if action == "completed" and not conn.execute(
                    "SELECT 1 FROM transactions WHERE idempotency_key=? AND status='committed' AND preview_sha256=?",
                    (job_id, job["preview_sha256"]),
                ).fetchone():
                    raise RunStoreError("Completion requires a matching committed transaction")
                job.update(state=action, detail=detail)
            else:
                raise RunStoreError("Unsupported job transition")
            job["updated_utc"] = now
            conn.execute("INSERT OR REPLACE INTO run_kv VALUES ('solve_job',?,?)", (json.dumps(job), now))
            conn.execute(
                "INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                "VALUES (?, 'solve', ?, ?, 1, ?, ?)",
                (now, "solve_job:" + action, job_id, job["state"], json.dumps(job)),
            )
            conn.execute("UPDATE run_meta SET updated_utc=?,projection_dirty=1 WHERE id=1", (now,))
        self.export_projections()
        return job

    def begin_transaction(
        self,
        *,
        idempotency_key: str,
        layer: str,
        preview_sha256: str,
        request: dict[str, Any],
        worker: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        """Insert a ``pending`` Saga row or return an existing row for ``idempotency_key``."""
        now = utc_now()
        with self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT * FROM transactions WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                return dict(existing), True

            unresolved = conn.execute(
                "SELECT tx_id, status FROM transactions WHERE status IN ('pending', 'unknown-interrupted')"
            ).fetchall()
            if unresolved:
                ids = [f"{r['tx_id']}({r['status']})" for r in unresolved]
                raise RunStoreError(
                    f"Writes frozen due to unresolved transaction(s): {', '.join(ids)}. Run `omp-fluent recover-tx`."
                )

            row = conn.execute("SELECT value_json FROM run_kv WHERE key='solve_job'").fetchone()
            if row:
                job = json.loads(row[0])
                part = request.get("segment")
                expected_key = job["job_id"] if part is None else f"{job['job_id']}:part:{part}"
                if (
                    job["state"] != "running"
                    or worker != job.get("worker")
                    or expected_key != idempotency_key
                    or job.get("lease_until", 0) <= time.time()
                    or job["preview_sha256"] != preview_sha256
                    or not conn.execute("SELECT 1 FROM grants WHERE grant_id=? AND status='active'", (job["grant_id"],)).fetchone()
                ):
                    raise RunStoreError("This run is reserved for the approved solve job")
            tx_id = f"tx-{secrets.token_hex(4)}"
            conn.execute(
                """
                INSERT INTO transactions (
                    tx_id, idempotency_key, layer, preview_sha256, status,
                    request_json, created_utc, updated_utc
                ) VALUES (?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (tx_id, idempotency_key, layer, preview_sha256, json.dumps(request, ensure_ascii=False), now, now),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, ?, 'tx_pending', ?, 1, 'pending', ?)
                """,
                (now, layer, tx_id, json.dumps({"idempotency_key": idempotency_key})),
            )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            assert row is not None
        self.export_projections()
        return dict(row), False

    def finalize_transaction(
        self,
        *,
        tx_id: str,
        status: str,
        checkpoint_ref: str | None = None,
        readback: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        boundary_areas: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        if status not in {"committed", "rolled_back", "unknown-interrupted"}:
            raise RunStoreError(f"Invalid terminal transaction status: {status!r}")
        snapshot_artifacts = []
        if status == "committed" and readback and readback.get("manual_control") == "save_reload":
            directory = self.run_dir / "solve" / "snapshots" / tx_id
            for filename, role in (("final.cas.h5", "snapshot_case"), ("final.dat.h5", "snapshot_data"),
                                   ("reload-receipt.json", "snapshot_reload_receipt")):
                snapshot_artifacts.append(self._describe_artifact(
                    path=directory / filename, role=role, producer="cfd_transaction"))
        now = utc_now()
        with self._connect(write=True) as conn:
            tx = conn.execute("SELECT layer, status FROM transactions WHERE tx_id=?", (tx_id,)).fetchone()
            if tx is None or tx["status"] != "pending":
                raise RunStoreError("Only pending transactions can be finalized")
            if snapshot_artifacts:
                if tx["layer"] != "solve":
                    raise RunStoreError("Snapshot registration requires a committed solve transaction")
                for artifact in snapshot_artifacts:
                    self._record_artifact(conn, artifact, now)
            if boundary_areas is not None:
                if status != "committed" or tx["layer"] != "mesh":
                    raise RunStoreError("Area registration requires a committed mesh transaction")
                conn.execute(
                    "INSERT OR REPLACE INTO run_kv (key,value_json,updated_utc) VALUES ('boundary_areas',?,?)",
                    (json.dumps(boundary_areas, allow_nan=False), now),
                )
                row = conn.execute("SELECT value_json FROM run_kv WHERE key='boundary_areas'").fetchone()
                if json.loads(row[0]) != boundary_areas:
                    raise RunStoreError("Area registration readback mismatch")
            conn.execute(
                """
                UPDATE transactions
                SET status = ?, checkpoint_ref = COALESCE(?, checkpoint_ref),
                    readback_json = ?, error_json = ?, updated_utc = ?
                WHERE tx_id = ?
                """,
                (
                    status,
                    checkpoint_ref,
                    json.dumps(readback, ensure_ascii=False) if readback is not None else None,
                    json.dumps(error, ensure_ascii=False) if error is not None else None,
                    now,
                    tx_id,
                ),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, ?, 'tx_finalize', ?, 1, ?, ?)
                """,
                (now, tx["layer"], tx_id, status, json.dumps({"error": error} if error else {"readback_ok": True})),
            )
            if status == "committed" and tx["layer"] == "mesh" and readback and "mesh_rel_path" in readback:
                conn.execute(
                    "UPDATE gates SET verdict=?,reason=?,updated_utc=? WHERE gate_id='mesh_quality'",
                    (Verdict.EVIDENCE_COMPLETE.value, f"measured mesh {tx_id}", now),
                )
            if status == "committed" and readback and "segment" in readback:
                for step in readback.get("methods", {}).get("recoveries", []):
                    if step.get("tx_id") == tx_id and step.get("memory"):
                        detail = {**step["memory"], "tx_id": tx_id}
                        conn.execute(
                            """
                            INSERT INTO events (utc,phase,action,target,mutating,status,detail_json)
                            VALUES (?, 'solve','memory_recovery',?,0,'committed',?)
                        """,
                            (now, tx_id, json.dumps(detail)),
                        )
                row = conn.execute("SELECT value_json FROM run_kv WHERE key='solve_job'").fetchone()
                if row:
                    job = json.loads(row[0])
                    job.update(
                        last_committed_tx=tx_id,
                        checkpoint=readback["resume_ref"],
                        segment=readback["segment"],
                        elapsed_s=readback["elapsed_s"],
                    )
                    conn.execute("UPDATE run_kv SET value_json=?,updated_utc=? WHERE key='solve_job'", (json.dumps(job), now))
                conn.execute(
                    "UPDATE gates SET verdict=?,reason='intermediate_segment',updated_utc=? WHERE gate_id='solve_integrity'",
                    (Verdict.UNKNOWN.value, now),
                )
            elif status == "committed" and readback and readback.get("manual_control"):
                conn.execute(
                    "UPDATE gates SET verdict=?,reason='manual_control_only',updated_utc=? WHERE gate_id='solve_integrity'",
                    (Verdict.UNKNOWN.value, now),
                )
            elif status == "committed" and readback and readback.get("regional_case_reloaded"):
                conn.execute(
                    "UPDATE gates SET verdict=?,reason='regional_setup_only',updated_utc=? WHERE gate_id='solve_integrity'",
                    (Verdict.UNKNOWN.value, now),
                )
            elif status == "committed" and tx["layer"] == "solve":
                conn.execute(
                    "UPDATE gates SET verdict = ?, reason = ?, updated_utc = ? WHERE gate_id = 'solve_integrity'",
                    (Verdict.EVIDENCE_COMPLETE.value, f"transaction {tx_id} verified via readback", now),
                )
            elif status == "unknown-interrupted":
                conn.execute(
                    "UPDATE gates SET verdict = ?, reason = ?, updated_utc = ? WHERE gate_id = 'solve_integrity'",
                    (Verdict.BLOCKED.value, f"transaction {tx_id} entered unknown-interrupted", now),
                )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            assert row is not None
        self.export_projections()
        return dict(row)

    def recover_transaction(
        self,
        *,
        tx_id: str,
        resolution: str,
        operator: str,
        approval_method: str = "oob-recover-tx",
    ) -> dict[str, Any]:
        if resolution not in {"rollback-verified", "mark-aborted", "reconciled"}:
            raise RunStoreError(f"Invalid recovery resolution: {resolution!r}")
        if not operator or not operator.strip():
            raise RunStoreError("operator must be a non-empty human identifier")
        method = approval_method.strip() or "oob-recover-tx"
        now = utc_now()
        new_status = "committed" if resolution == "reconciled" else "rolled_back"
        with self._connect(write=True) as conn:
            row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            if row is None:
                raise RunStoreError(f"Unknown transaction id: {tx_id}")
            if row["status"] not in {"pending", "unknown-interrupted"}:
                raise RunStoreError(f"Transaction {tx_id} is already terminal ({row['status']})")
            conn.execute(
                """
                UPDATE transactions
                SET status = ?, resolution = ?, operator = ?, updated_utc = ?
                WHERE tx_id = ?
                """,
                (new_status, resolution, operator.strip(), now, tx_id),
            )
            conn.execute(
                """
                INSERT INTO events (utc, phase, action, target, mutating, status, detail_json)
                VALUES (?, 'solve', 'recover_tx', ?, 1, ?, ?)
                """,
                (
                    now,
                    tx_id,
                    new_status,
                    json.dumps({"resolution": resolution, "operator": operator.strip(), "approval_method": method}),
                ),
            )
            remaining = conn.execute(
                "SELECT COUNT(*) AS cnt FROM transactions WHERE status IN ('pending', 'unknown-interrupted')"
            ).fetchone()
            if remaining is not None and int(remaining["cnt"]) == 0:
                patch = json.loads(row["request_json"]).get("patch", {})
                if resolution == "reconciled" and patch.keys() & {"initialize", "save_reload"}:
                    gate_verdict = Verdict.UNKNOWN.value
                    gate_reason = "manual_control_only"
                elif resolution == "reconciled" and patch.get("regional_setup"):
                    gate_verdict = Verdict.UNKNOWN.value
                    gate_reason = "regional_setup_only"
                elif resolution == "reconciled":
                    gate_verdict = Verdict.EVIDENCE_COMPLETE.value
                    gate_reason = f"transaction {tx_id} reconciled by {operator.strip()}"
                else:
                    gate_verdict = Verdict.UNKNOWN.value
                    gate_reason = f"transaction {tx_id} recovered ({resolution}) by {operator.strip()}; re-verification required"
                conn.execute(
                    "UPDATE gates SET verdict = ?, reason = ?, approver = ?, approval_method = ?, updated_utc = ? WHERE gate_id = 'solve_integrity'",
                    (gate_verdict, gate_reason, operator.strip(), method, now),
                )
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            updated = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            assert updated is not None
        self.export_projections()
        return dict(updated)

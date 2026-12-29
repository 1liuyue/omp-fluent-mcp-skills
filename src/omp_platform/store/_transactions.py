"""Saga transaction and solve-job state machine mixin for RunStore."""
from __future__ import annotations

import json
import math
import os
import secrets
import sqlite3
from contextlib import ExitStack
import time
from typing import Any

import psutil

from ..verdicts import Verdict
from ._grants import grant_allows
from ._schema import RunStoreError, utc_now
from ._coordination import execution_fence, same_process
from ._lineage import put, request_stop


def transaction_outcome(tx) -> str:
    """Interpret legacy v3 rows without treating an operator resolution as a solver readback."""
    if tx["resolution"] is not None:
        return {"mark-aborted": "operator_aborted", "rollback-verified": "operator_rollback_attested",
                "reconciled": "operator_reconciled"}.get(tx["resolution"], "unverified_resolution")
    if tx["status"] != "rolled_back":
        return tx["status"]
    error = json.loads(tx["error_json"] or "{}")
    if not tx["checkpoint_ref"] or error.get("stage") in {"checkpoint", "rollback_unverified"}:
        return "rollback_unverified"
    # Older Saga rows persisted the verified terminal status and reference, not the RPC result.
    if "rollback" in error:
        proof = error["rollback"]
        if (not isinstance(proof, dict) or proof.get("verified") is not True
                or proof.get("checkpoint_ref", tx["checkpoint_ref"]) != tx["checkpoint_ref"]):
            return "rollback_unverified"
    return "rollback_verified"


def _require_resume_segment(conn, job):
    tx = conn.execute("SELECT * FROM transactions WHERE tx_id=? AND layer='solve'", (job.get("resume_tx"),)).fetchone()
    if (not tx or transaction_outcome(tx) != "committed" or tx["tx_id"] != job.get("last_committed_tx")
            or tx["preview_sha256"] != job["preview_sha256"]
            or tx["idempotency_key"] != f"{job['job_id']}:part:{job['segment']}"):
        raise RunStoreError("invalid_resume_transaction")
    state = json.loads(tx["readback_json"] or "{}")
    if (state.get("restartable") is not True or not state.get("resume_ref")
            or state["resume_ref"] != job.get("checkpoint") or state.get("segment") != job["segment"]):
        raise RunStoreError("invalid_resume_checkpoint")


def _record_solve_gate(conn, verdict, reason, now, *, operator=None, method=None):
    """An automatic ledger update must not overwrite a named human decision."""
    conn.execute(
        "UPDATE gates SET verdict=?,reason=?,updated_utc=?,approver=?,approval_method=? "
        "WHERE gate_id='solve_integrity' AND approver IS NULL AND verdict NOT IN ('PASS','FAIL-ACCEPTED')",
        (verdict.value, reason, now, operator, method),
    )


_OWNER_FIELDS = ('job_id', 'grant_id', 'task_id', 'instruction_id', 'preview_sha256', 'worker', 'generation',
                 'pid', 'process_start')


def _owner(job):
    return {name: job.get(name) for name in _OWNER_FIELDS}


def _verify_claim_pin(conn, job, *, historical=False):
    pin = conn.execute('SELECT value_json FROM run_kv WHERE key=?', ('task_owner:' + job['worker'],)).fetchone()
    if historical and not pin and not conn.execute("SELECT 1 FROM run_kv WHERE key='task_lineage'").fetchone():
        return  # Only a pre-lineage claim can predate these pins.
    if not pin or json.loads(pin[0]) != _owner(job):
        raise RunStoreError('execution_owner_changed')


def _verify_job_receipt(view, job, tx_id):
    """The claim and the transaction must identify the same worker generation."""
    claim = view.get_kv('task_tx:' + tx_id)
    if claim is None and not view.get_kv('task_lineage') and not view.get_kv('task_owner:' + job['worker']):
        return  # A pre-lineage claim without pins.
    if claim != _owner(job):
        raise RunStoreError('transaction_owner_changed')


def _verify_owner(conn, job, worker, *, remote=False, freeze=False):
    """A lease is renewable only by the process that owns this exact claim.

    A controller may unpause a live lease; expiry only permits recording the
    uncertainty of a pending call, never new work or successful publication.
    """
    if (not job or not worker or job.get('worker') != worker
            or job['state'] not in ('running', 'paused', 'interrupting')
            or not remote and job.get('pid') != os.getpid() or not same_process(job)):
        raise RunStoreError('lost_worker_lease')
    until = job.get('lease_until')
    if not freeze and (type(until) not in (int, float) or not time.time() < until < math.inf):
        raise RunStoreError('lost_worker_lease')
    _verify_claim_pin(conn, job)


def _verify_publication(view, conn, tx_id, status):
    owner = view.get_kv('task_tx:' + tx_id)
    job = view.get_kv('solve_job')
    if not owner:
        if job:
            raise RunStoreError('transaction_owner_unverified')
        return
    if owner.get('direct'):
        if job or owner['pid'] != os.getpid() or not same_process(owner):
            raise RunStoreError('transaction_owner_changed')
        if status == 'committed':
            view.verify_execution_interval(owner['grant_id'], owner['actions'])
        return
    if not job or _owner(job) != owner:
        raise RunStoreError('transaction_owner_changed')
    _verify_owner(conn, job, owner['worker'], freeze=status == 'unknown-interrupted')
    if status == 'committed':
        if job['state'] != 'running':
            raise RunStoreError('execution_interval_changed')
        view.verify_execution_interval(job['grant_id'], ['solve'])


class _TransactionsMixin:
    """Saga transactions, worker leases, and solve-job transitions."""

    def has_unresolved_transactions(self) -> list[dict[str, Any]]:
        with self._connect(write=False) as conn:
            rows = conn.execute(
                "SELECT tx_id, idempotency_key, status, updated_utc FROM transactions "
                "WHERE status IN ('pending', 'unknown-interrupted')"
            ).fetchall()
            return [dict(r) for r in rows]

    def has_committed_solution(self):
        """Fact only: a terminal solve, never a segment, manual attestation or acceptance."""
        with self._connect() as conn:
            return conn.execute("SELECT 1 FROM transactions WHERE layer='solve' AND status='committed' "
                                "AND resolution IS NULL AND json_extract(request_json,'$.patch.solve_spec')=1 "
                                "LIMIT 1").fetchone() is not None

    def verify_execution_owner(self, worker, *, running=False):
        with self.read_snapshot() as view, view._connect() as conn:
            job = view.get_kv('solve_job')
            _verify_owner(conn, job, worker)
            if running and job['state'] != 'running':
                raise RunStoreError('operator_interrupt' if job['state'] == 'interrupting' else 'worker_paused')
            return job

    def heartbeat(self, worker: str, *, observation: dict | None = None) -> dict:
        """Renew only a live lease. Observations and the corresponding progress pointer are atomic."""
        with self._connect(write=True) as conn:
            job = self._read_view(conn).get_kv('solve_job')
            _verify_owner(conn, job, worker)
            if observation is not None and job['state'] == 'interrupting':
                raise RunStoreError('operator_interrupt')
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

    @execution_fence()
    def transition_solve_job(
        self,
        job_id: str,
        action: str,
        *,
        grant_id: str = "",
        preview_sha256: str = "",
        qualification_required: bool = False,
        worker: str = "",
        detail: str = "",
        binding_check=None,
    ) -> dict[str, Any]:
        """Single durable job per frozen Run. No external call or automatic takeover under this lock."""
        required = {"solve"}
        if action in {"submit", "claim", "retry", "resume"}:
            from ..tx.permissions import required_solve_actions
            integrity = self.verify_spec_snapshot_integrity()
            if not integrity["ok"]:
                raise RunStoreError("Invalid solve specification")
            required.update(required_solve_actions(integrity.get("spec") or {}, delivery=True))
            if qualification_required:
                required.add('qualify')
            if integrity.get("anchored"):
                self.require_task_not_stopped(integrity)
            if action != 'resume' or (self.get_kv('solve_job') or {}).get('state') != 'paused':
                self.check_execution_start()
        elif action == 'interrupt':
            current = self.get_kv('solve_job') or {}
            if current.get('job_id') == job_id and current.get('state') in ('queued', 'paused', 'running'):
                request_stop(self, 'operator_interrupt')
        now = utc_now()
        with self._connect(write=True) as conn:
            if binding_check is not None:
                binding_check()
            row = conn.execute("SELECT value_json FROM run_kv WHERE key='solve_job'").fetchone()
            job = json.loads(row[0]) if row else None
            previous_owner = job
            if action == "submit" and job and (
                    job["job_id"] != job_id or job["preview_sha256"] != preview_sha256 or job["grant_id"] != grant_id):
                raise RunStoreError("A different job already owns this Run")
            if action != "submit" and (not job or job["job_id"] != job_id):
                raise RunStoreError("No matching job")
            if action in ('retry', 'reconcile') and job.get('worker'):
                _verify_claim_pin(conn, job, historical=True)
            if action in {"submit", "claim", "pause", "resume", "retry"}:
                grant = self._read_view(conn).get_active_grant()
                expected = (grant_id or "autonomous") if action == "submit" else (job["grant_id"] or "autonomous")
                if not grant_allows(grant, required, grant_id=expected):
                    raise RunStoreError("Missing or changed solve grant")
                if action != "pause" and self._execution_stopped(conn):
                    raise RunStoreError("task_stopped")
                if action != "pause" and conn.execute("SELECT 1 FROM recovery_state WHERE halted=1").fetchone():
                    raise RunStoreError("recovery_halted")
                if action == "submit" and job:
                    return job
                if action in {"claim", "retry", "resume"}:
                    # A live unpause retains the lease. Only a new owner restores a checkpoint.
                    if (action == "resume" and job["state"] == "resumable"
                            or action == "claim" and job.get("resume_tx")):
                        _require_resume_segment(conn, job)
                    if any(transaction_outcome(t) != "rollback_verified" for t in conn.execute(
                        "SELECT * FROM transactions WHERE layer='solve' AND (status='rolled_back' OR resolution IS NOT NULL)"
                    )):
                        raise RunStoreError("Retry or resume requires verified compensation")
                if action in {"submit", "claim", "pause", "resume"}:
                    interrupted = conn.execute(
                        "SELECT status FROM transactions WHERE status IN ('pending','unknown-interrupted')"
                    ).fetchall()
                    if any(t["status"] != "pending" or action not in {"pause", "resume"}
                           or not job.get("worker") for t in interrupted):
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
                    "grant_id": grant_id or "autonomous",
                    "preview_sha256": preview_sha256,
                    "state": "queued",
                    "created_utc": now,
                }
                view = self._read_view(conn)
                instruction = view.get_kv('task_instruction') or {}
                lineage = view.get_kv('task_lineage') or {}
                if instruction.get('grant_id') == job["grant_id"]:
                    job.update(task_id=instruction['task_id'], instruction_id=instruction['instruction_id'])
                elif lineage.get('task_id'):
                    job.update(
                        task_id=lineage['task_id'],
                        instruction_id=instruction.get('instruction_id') or f"autonomous:{lineage['member_id']}",
                    )
            elif action == "retry" and not conn.execute("SELECT 1 FROM transactions WHERE layer='solve'").fetchone():
                if (
                    job["state"] != "blocked"
                    or not job.get("worker")
                    or job.get("last_committed_tx")
                    or job.get("detail") in ("worker_lost_no_replay", "operator_interrupt", "worker_interrupted")
                    or job.get("latest")
                    or job["preview_sha256"] != preview_sha256
                    or conn.execute("SELECT 1 FROM transactions WHERE status IN ('pending','unknown-interrupted')").fetchone()
                ):
                    raise RunStoreError("Preflight retry requires an unchanged, never-started solver plan")
                job.update(state="queued", detail="explicit_preflight_retry")
                job.pop("worker")
            elif action == "retry" and job.get("last_committed_tx"):
                tx = conn.execute("SELECT * FROM transactions ORDER BY rowid DESC LIMIT 1").fetchone()
                prev = conn.execute("SELECT * FROM transactions WHERE layer='solve' AND status='committed' "
                                    "AND resolution IS NULL ORDER BY rowid DESC LIMIT 1").fetchone()
                if (
                    job["state"] != "blocked"
                    or job["preview_sha256"] != preview_sha256
                    or not prev
                    or prev["tx_id"] != job["last_committed_tx"]
                    or prev["preview_sha256"] != preview_sha256
                    or not tx["idempotency_key"].startswith(job_id + ":part:")
                    or transaction_outcome(tx) != "rollback_verified"
                    or tx["preview_sha256"] != preview_sha256
                    or tx["checkpoint_ref"] != job["checkpoint"]
                    or not json.loads(prev["readback_json"])["restartable"]
                    or json.loads(prev["readback_json"])["resume_ref"] != tx["checkpoint_ref"]
                ):
                    raise RunStoreError("Retry requires a verified rollback to the last committed identical plan")
                _verify_job_receipt(self._read_view(conn), job, tx["tx_id"])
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
                    or transaction_outcome(tx) != "rollback_verified"
                    or tx["layer"] != "solve" or tx["preview_sha256"] != preview_sha256
                    or tx["checkpoint_ref"] != "empty-owned:" + tx["tx_id"]
                    or conn.execute("SELECT 1 FROM transactions WHERE layer='solve' AND status!='rolled_back'").fetchone()
                ):
                    raise RunStoreError("Retry requires verified empty baseline and unchanged plan")
                _verify_job_receipt(self._read_view(conn), job, tx["tx_id"])
                job = dict(
                    job_id=job_id.split(":")[0] + ":" + tx["tx_id"],
                    generation=job['generation'],
                    grant_id=job['grant_id'],
                    **{key: job[key] for key in ('task_id', 'instruction_id') if key in job},
                    preview_sha256=preview_sha256,
                    created_utc=now,
                    state="queued",
                )
            elif action == "claim":
                if not worker or job["state"] != "queued":
                    raise RunStoreError("Job already claimed or terminal; do not replay")
                if conn.execute('SELECT 1 FROM run_kv WHERE key=?', ('task_owner:' + worker,)).fetchone():
                    raise RunStoreError('worker_id_reused')
                job.update(
                    state="running",
                    worker=worker,
                    pid=os.getpid(),
                    process_start=psutil.Process().create_time(),
                    generation=job.get("generation", 0) + 1,
                    heartbeat_utc=now,
                    lease_until=time.time() + 30,
                )
                put(conn, 'task_owner:' + worker, _owner(job))
            elif action == "resume" and job["state"] == "resumable":
                job.update(state="queued", detail="explicit_checkpoint_resume")
            elif action in {"pause", "resume", "interrupt"}:
                if job["state"] not in ("paused", "running", "queued"):
                    raise RunStoreError("No controllable job")
                if action == "interrupt":
                    job.update(state="interrupting" if job.get("worker") else "blocked", detail="operator_interrupt")
                elif action == "resume" and job["state"] == "paused":
                    if job.get('worker'):
                        _verify_owner(conn, job, job['worker'], remote=True)
                    job.update(state="running" if job.get("worker") else "queued")
                elif action == "pause" and job["state"] != "paused":
                    job.update(state="paused")
                else:
                    raise RunStoreError("Invalid pause/resume transition")
            elif action == "reconcile":
                if not job.get("worker") or job["state"] not in ("running", "paused", "interrupting"):
                    raise RunStoreError("No leased job")
                tx = conn.execute("SELECT * FROM transactions ORDER BY rowid DESC LIMIT 1").fetchone()
                committed = (tx and tx["layer"] == "solve" and transaction_outcome(tx) == "committed"
                             and tx["preview_sha256"] == job["preview_sha256"])
                resumable = (committed and job["state"] != "interrupting"
                             and tx["idempotency_key"].startswith(job_id + ":part:")
                             and json.loads(tx["readback_json"] or "{}").get("restartable") is True)
                if same_process(job, require_exit=bool(resumable)):
                    raise RunStoreError('Live owner; never take over on timeout alone')
                if tx and tx["status"] in ("pending", "unknown-interrupted"):
                    conn.execute(
                        "UPDATE transactions SET status='unknown-interrupted', updated_utc=? WHERE tx_id=?",
                        (now, tx["tx_id"]),
                    )
                    _record_solve_gate(conn, Verdict.BLOCKED, 'worker_lost', now)
                    job.update(state="unknown-interrupted", detail="worker_lost_during_transaction", tx_id=tx["tx_id"])
                elif committed and tx["idempotency_key"] == job_id:
                    _verify_job_receipt(self._read_view(conn), job, tx["tx_id"])
                    job.update(state="completed", detail=tx["tx_id"], reconciled=True)
                elif resumable:
                    if tx["tx_id"] != job.get("resume_tx"):
                        _verify_job_receipt(self._read_view(conn), job, tx["tx_id"])
                    job.update(state="resumable", resume_tx=tx["tx_id"], detail="worker_lost_between_segments")
                    job.pop("worker")
                else:
                    job.update(state="blocked", detail="worker_lost_no_replay")
            elif action in {"completed", "blocked", "unknown-interrupted"}:
                _verify_owner(conn, job, worker, freeze=action == 'unknown-interrupted')
                if action == "completed":
                    tx = conn.execute(
                        "SELECT tx_id FROM transactions WHERE idempotency_key=? AND status='committed' AND layer='solve' "
                        "AND resolution IS NULL AND preview_sha256=?",
                        (job_id, job["preview_sha256"]),
                    ).fetchone()
                    if not tx or detail and detail != tx["tx_id"]:
                        raise RunStoreError("Completion requires a matching committed transaction")
                    detail = tx["tx_id"]
                    _verify_job_receipt(self._read_view(conn), job, detail)
                job.update(state=action, detail=detail)
            else:
                raise RunStoreError("Unsupported job transition")
            if action == 'retry' and same_process(previous_owner, require_exit=True):
                raise RunStoreError('Previous worker is still alive')
            job["updated_utc"] = now
            conn.execute("INSERT OR REPLACE INTO run_kv VALUES ('solve_job',?,?)", (json.dumps(job), now))
            conn.execute(
                "INSERT INTO events (utc,phase,action,target,mutating,status,detail_json) "
                "VALUES (?, 'solve', ?, ?, 1, ?, ?)",
                (now, "solve_job:" + action, job_id, job["state"], json.dumps(job)),
            )
            conn.execute("UPDATE run_meta SET updated_utc=?,projection_dirty=1 WHERE id=1", (now,))
        self._project_committed()
        return job

    def transaction_for_key(self, key):
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM transactions WHERE idempotency_key=?", (key,)).fetchone()
            return dict(row) if row else None

    @execution_fence()
    def begin_transaction(
        self,
        *,
        idempotency_key: str,
        layer: str,
        preview_sha256: str,
        request: dict[str, Any],
        worker: str | None = None,
        grant_id: str | None = None,
        required_actions=(),
    ) -> tuple[dict[str, Any], bool]:
        """Insert a ``pending`` Saga row or return an existing row for ``idempotency_key``."""
        if self.get_kv('spec_snapshot_sha256'):
            anchor = self.verify_spec_snapshot_integrity()
            if not anchor['ok']:
                raise RunStoreError('invalid_spec_snapshot')
            self.require_task_not_stopped(anchor)
        now = utc_now()
        with self._connect(write=True) as conn:
            existing = conn.execute(
                "SELECT * FROM transactions WHERE idempotency_key = ?",
                (idempotency_key,),
            ).fetchone()
            if existing is not None:
                return dict(existing), True
            self.require_external_clear(continuing=True)
            view = self._read_view(conn)
            if layer == 'solve' and request.get('patch', {}).get('solve_spec') and view.has_committed_solution():
                raise RunStoreError('solve_already_committed:delivery_only')
            if layer == 'mesh' and 'build_mesh' in request.get('patch', {}) and conn.execute(
                    "SELECT 1 FROM transactions WHERE layer='mesh' AND status='committed' AND "
                    "(json_type(request_json,'$.patch.build_mesh') IS NOT NULL OR "
                    " json_type(readback_json,'$.mesh_rel_path') IS NOT NULL)").fetchone():
                raise RunStoreError('mesh_already_committed_create_new_run')
            if grant_id is None and view.get_kv('task_instruction'):
                grant_id = (view.get_active_grant() or {}).get('grant_id')
                if not grant_id:
                    raise RunStoreError('execution_interval_changed')
            actions = sorted({layer, *required_actions})
            if grant_id is not None:
                view.require_current_grant(grant_id, actions)
            unresolved = conn.execute(
                "SELECT tx_id, status FROM transactions WHERE status IN ('pending', 'unknown-interrupted')"
            ).fetchall()
            if unresolved:
                ids = [f"{r['tx_id']}({r['status']})" for r in unresolved]
                raise RunStoreError(
                    f"Writes frozen due to unresolved transaction(s): {', '.join(ids)}. Reconcile via recover_tx or `omp-fluent recover-tx`."
                )

            row = conn.execute("SELECT value_json FROM run_kv WHERE key='solve_job'").fetchone()
            if row:
                job = json.loads(row[0])
                _verify_owner(conn, job, worker)
                part = request.get('segment')
                expected_key = job["job_id"] if part is None else f"{job['job_id']}:part:{part}"
                if (
                    job["state"] != "running"
                    or expected_key != idempotency_key
                    or job["preview_sha256"] != preview_sha256
                    or not grant_allows(view.get_active_grant(), grant_id=job["grant_id"])
                ):
                    raise RunStoreError("This run is reserved for the approved solve job")
            tx_id = f"tx-{secrets.token_hex(4)}"
            if row:
                put(conn, 'task_tx:' + tx_id, _owner(job))
            elif worker:
                raise RunStoreError('worker_claim_required')
            elif grant_id is not None:
                put(conn, 'task_tx:' + tx_id, dict(direct=True, pid=os.getpid(), process_start=psutil.Process().create_time(),
                                                 grant_id=grant_id, actions=actions))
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
        self._project_committed()
        return dict(row), False

    def commit_execution(self, tx_id, **evidence):
        """A lost acknowledgement after COMMIT must never initiate solver compensation."""
        from ._publication import PublicationUncertain
        try:
            return self.finalize_transaction(tx_id=tx_id, status='committed', **evidence)
        except Exception as error:
            try:
                with self._connect() as conn:
                    row = conn.execute('SELECT * FROM transactions WHERE tx_id=?', (tx_id,)).fetchone()
            except (sqlite3.Error, OSError, RunStoreError) as interrupted:
                raise PublicationUncertain('commit_confirmation_unavailable') from interrupted
            if row and transaction_outcome(row) == 'committed':
                return dict(row, outcome='committed', acknowledgement_error=type(error).__name__)
            if not row or row['status'] != 'pending':
                raise PublicationUncertain('commit_confirmation_unavailable') from error
            raise

    def finalize_transaction(
        self,
        *,
        tx_id: str,
        status: str,
        checkpoint_ref: str | None = None,
        readback: dict[str, Any] | None = None,
        error: dict[str, Any] | None = None,
        boundary_areas: dict[str, float] | None = None,
        publication=None,
        binding_check=None,
        segment_pins=None,
    ) -> dict[str, Any]:
        if status not in {"committed", "rolled_back", "unknown-interrupted"}:
            raise RunStoreError(f"Invalid terminal transaction status: {status!r}")
        if status == "rolled_back" and error and (
                error.get("stage") == "rollback_unverified" or "rollback" in error
                and transaction_outcome(dict(status=status, checkpoint_ref=checkpoint_ref,
                                             error_json=json.dumps(error), resolution=None)) != "rollback_verified"):
            status = "unknown-interrupted"
        now = utc_now()

        def write_terminal(conn):
            tx = conn.execute(
                "SELECT layer,status,json_extract(request_json,'$.patch.solve_spec') AS terminal "
                "FROM transactions WHERE tx_id=?", (tx_id,)
            ).fetchone()
            if tx is None or tx["status"] != "pending":
                raise RunStoreError("Only pending transactions can be finalized")
            _verify_publication(self._read_view(conn), conn, tx_id, status)
            if status == 'committed' and binding_check is not None:
                binding_check()
            if publication and tx['layer'] != ('mesh' if publication.kind == 'mesh' else 'solve'):
                raise RunStoreError('publication_layer_mismatch')
            if status == 'committed' and (checkpoint_ref or (readback or {}).get('resume_ref')):
                from ..tx.segments import require_retained_checkpoint
                require_retained_checkpoint(conn, checkpoint_ref)
                require_retained_checkpoint(conn, (readback or {}).get('resume_ref'))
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
                    json.dumps(readback, ensure_ascii=False, allow_nan=False) if readback is not None else None,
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
                _record_solve_gate(conn, Verdict.UNKNOWN, 'intermediate_segment', now)
            elif status == "committed" and readback and readback.get("manual_control"):
                _record_solve_gate(conn, Verdict.UNKNOWN, 'manual_control_only', now)
            elif status == "committed" and readback and readback.get("regional_case_reloaded"):
                _record_solve_gate(conn, Verdict.UNKNOWN, 'regional_setup_only', now)
            elif status == "committed" and tx["layer"] == "solve":
                if tx["terminal"]:
                    _record_solve_gate(conn, Verdict.UNKNOWN, 'terminal_commit_requires_replay', now)
                else:
                    _record_solve_gate(conn, Verdict.EVIDENCE_COMPLETE, f"transaction {tx_id} verified via readback", now)
            elif status == "unknown-interrupted":
                _record_solve_gate(conn, Verdict.BLOCKED, f"transaction {tx_id} entered unknown-interrupted", now)
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            assert row is not None
            if segment_pins is not None:
                from ..tx.segments import require_checkpoint_pins
                require_checkpoint_pins(self.run_dir, segment_pins)
            return row

        with ExitStack() as stack:
            if publication is not None:
                if (publication.store is not self or publication.tx_id != tx_id or publication.kind != 'mesh'
                        or status != 'committed' or not readback or readback.get('tx_id') != tx_id):
                    raise RunStoreError('publication_transaction_mismatch')
            elif status == 'committed' and readback and (readback.get('final_verified') or
                    readback.get('manual_control') == 'save_reload' or readback.get('regional_case_reloaded')):
                from ._publication import terminal_publication
                publication, readback = terminal_publication(self, tx_id, readback, stack)
            if publication is not None:
                row = publication._commit(finalize=write_terminal)
            else:
                with execution_fence(), self._connect(write=True) as conn:
                    row = write_terminal(conn)
        result = dict(row, outcome=transaction_outcome(row))
        if warning := self._project_committed():
            result['projection_error'] = warning
        return result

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
        if self.has_live_external_process():
            raise RunStoreError("Live external process; cannot resolve transaction while solver process is still running")
        now = utc_now()
        new_status = "committed" if resolution == "reconciled" else "rolled_back"
        with self._connect(write=True) as conn:
            row = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            if row is None:
                raise RunStoreError(f"Unknown transaction id: {tx_id}")
            if row["status"] not in {"pending", "unknown-interrupted"}:
                raise RunStoreError(f"Transaction {tx_id} is already terminal ({row['status']})")
            if row["status"] == "pending":
                # A running RPC can still mutate the solver after an operator checks it.
                view = self._read_view(conn)
                job = view.get_kv('solve_job')
                if job and job.get('worker'):
                    _verify_claim_pin(conn, job, historical=True)
                    _verify_job_receipt(view, job, tx_id)
                    owner = job
                else:
                    owner = view.get_kv('task_tx:' + tx_id)
                if owner and same_process(owner, require_exit=True):
                    raise RunStoreError('Live owner; cannot resolve a pending transaction')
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
                elif resolution == "reconciled" and (patch.get("solve_spec") or "segment" in json.loads(row["request_json"])):
                    gate_verdict = Verdict.UNKNOWN.value
                    gate_reason = "operator_reconciled_without_solver_readback"
                elif resolution == "reconciled":
                    gate_verdict = Verdict.EVIDENCE_COMPLETE.value
                    gate_reason = f"transaction {tx_id} reconciled by {operator.strip()}"
                else:
                    gate_verdict = Verdict.UNKNOWN.value
                    gate_reason = f"transaction {tx_id} recovered ({resolution}) by {operator.strip()}; re-verification required"
                _record_solve_gate(conn, Verdict(gate_verdict), gate_reason, now, operator=operator.strip(), method=method)
            conn.execute("UPDATE run_meta SET updated_utc = ?, projection_dirty = 1 WHERE id = 1", (now,))
            updated = conn.execute("SELECT * FROM transactions WHERE tx_id = ?", (tx_id,)).fetchone()
            assert updated is not None
        self._project_committed()
        return dict(updated, outcome=transaction_outcome(updated))

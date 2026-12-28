"""Read one running worker's published batches without connecting to Fluent."""
from datetime import datetime
import json
from pathlib import Path
import shutil
import sqlite3
import time

import psutil

from omp_platform.convergence.criteria import convergence_plan
from omp_platform.convergence.diagnostics import monitor_diagnosis
from omp_platform.jobs.convergence import Convergence
from omp_platform.jobs.supervision import _host_reserve_bytes
from omp_platform.post.transient_flow import _identity
from omp_platform.post.transient_progress import _encoded, transient_summary
from omp_platform.security import resolve_confined_path
from omp_platform.store import RunStore, RunStoreError, sha256_file
from omp_platform.tx import compute_preview_sha256
from omp_platform.tx.case_spec_ir import is_finite_number
from omp_platform.tx.spec_compiler import _unique_fields
from omp_platform.utils import utc_now_z
from omp_platform.verdicts import Verdict


def _snapshot(store, pin):
    meta = store.get_run_meta(flush_projections=False)
    anchor = store.verify_spec_snapshot_integrity()
    if (meta["run_id"] != store.run_dir.name or not meta["spec_sha256"]
            or not anchor["ok"] or not anchor["anchored"] or not anchor.get("input_manifest_sha256")
            or anchor["snapshot_file_sha256"] != pin or store.get_kv("spec_snapshot_sha256") != pin):
        raise ValueError("unverified_run_snapshot")
    return anchor


def _load(value):
    return json.loads(value, object_pairs_hook=_unique_fields)


def _retried_segment(db, tx, job, claim):
    """Only a verified rollback followed by explicit retry can retire earlier observations."""
    key = job["job_id"]
    request = _load(tx["request_json"])
    part = request["segment"]
    lifecycle = db.execute("SELECT seq,action,status FROM events WHERE phase='solve' AND target=? "
                           "AND action IN ('tx_pending','tx_finalize') ORDER BY seq", (tx["tx_id"],)).fetchall()
    if (tx["resolution"] is not None or type(part) is not int or part < 1
            or tx["idempotency_key"] != f"{key}:part:{part}"
            or [(e["action"], e["status"]) for e in lifecycle] !=
               [("tx_pending", "pending"), ("tx_finalize", "rolled_back")]):
        raise ValueError("unbound_worker_sample")
    start, end = (e["seq"] for e in lifecycle)
    followup = db.execute("SELECT action,status,detail_json FROM events WHERE phase='solve' AND target=? "
                          "AND seq>? AND seq<=? AND action IN ('solve_job:retry','solve_job:claim') "
                          "ORDER BY seq LIMIT 2", (key, end, claim["seq"])).fetchall()
    if [(e["action"], e["status"]) for e in followup] != [
            ("solve_job:retry", "queued"), ("solve_job:claim", "running")]:
        raise ValueError("unbound_worker_sample")
    retry, owner = (_load(e["detail_json"]) for e in followup)
    base = db.execute("SELECT readback_json,idempotency_key FROM transactions WHERE tx_id=? AND layer='solve' "
                      "AND preview_sha256=? AND status='committed'", (retry["resume_tx"], job["preview_sha256"])).fetchone()
    checkpoint = _load(base["readback_json"]) if base else {}
    generation = retry["generation"]
    if (not base or checkpoint["restartable"] is not True or type(checkpoint["segment"]) is not int
            or base["idempotency_key"] != f"{key}:part:{checkpoint['segment']}"
            or checkpoint["segment"] + 1 != part or not tx["checkpoint_ref"]
            or not tx["checkpoint_ref"] == request["checkpoint"] == checkpoint["resume_ref"]
            or type(generation) is not int or not 0 < generation < job["generation"]
            or type(owner["generation"]) is not int or owner["generation"] != generation + 1
            or any(e["job_id"] != key or e["preview_sha256"] != job["preview_sha256"]
                   or e["detail"] != "explicit_segment_retry" or e["checkpoint"] != tx["checkpoint_ref"]
                   or e["resume_tx"] != retry["resume_tx"] or e["last_committed_tx"] != retry["resume_tx"]
                   for e in (retry, owner))):
        raise ValueError("unverified_segment_retry")
    return start, end


def _resampled(db, job, events, index, row, attempts):
    """A read gap is a control event, never a completed batch."""
    if index + 1 == len(events):
        raise ValueError("awaiting_worker_sample")
    following = events[index + 1]
    sample = _load(following["detail_json"])
    controls = db.execute("SELECT action,status,detail_json FROM events WHERE phase='solve' AND target=? "
                          "AND seq>? AND seq<? AND action LIKE 'solve_job:%' ORDER BY seq",
                          (job["job_id"], events[index]["seq"], following["seq"])).fetchall()
    if (set(row) != {"decision", "reason", "tx_id", "elapsed_s", "peak_sampled_rss_bytes", "min_free_disk_bytes"}
            or not isinstance(row["reason"], str) or not row["reason"]
            or sample["tx_id"] != row["tx_id"] or type(sample["resamples"]) is not int
            or sample["resamples"] != attempts + 1
            or [(e["action"], e["status"]) for e in controls] != [
                ("solve_job:pause", "paused"), ("solve_job:resume", "running")]):
        raise ValueError("unverified_sample_resume")
    pause, resume = (_load(e["detail_json"]) for e in controls)
    claim = db.execute("SELECT detail_json FROM events WHERE phase='solve' AND target=? AND seq<? "
                       "AND action='solve_job:claim' AND status='running' ORDER BY seq DESC LIMIT 1",
                       (job["job_id"], events[index]["seq"])).fetchone()
    owner = _load(claim["detail_json"])
    if any(e["job_id"] != job["job_id"] or e["preview_sha256"] != job["preview_sha256"]
           or _encoded(e["latest"]) != _encoded(row) or e["worker"] != owner["worker"]
           or _encoded(e["generation"]) != _encoded(owner["generation"]) for e in (pause, resume)):
        raise ValueError("unverified_sample_resume")


def _published(store, anchor, mode):
    with store._connect(write=False) as db:
        db.execute("BEGIN")
        entry = db.execute("SELECT value_json FROM run_kv WHERE key='solve_job'").fetchone()
        if not entry or (job := _load(entry[0]))["state"] != "running":
            raise ValueError("running_worker_required")
        key, digest = job["job_id"], job["preview_sha256"]
        claim = db.execute("SELECT seq,detail_json FROM events WHERE phase='solve' AND target=? "
                           "AND action='solve_job:claim' AND status='running' ORDER BY seq DESC LIMIT 1",
                           (key,)).fetchone()
        if (not claim or not job.get("worker") or type(job["generation"]) is not int or job["generation"] <= 0
                or type(job["pid"]) is not int or job["pid"] <= 0 or len(digest) != 64
                or key.partition(":")[0] != "job-" + digest[:20]):
            raise ValueError("unbound_worker")
        owner = _load(claim["detail_json"])
        if any(_encoded(owner[k]) != _encoded(job[k]) for k in
               ("job_id", "worker", "pid", "process_start", "generation", "preview_sha256")):
            raise ValueError("unbound_worker")
        events = db.execute("SELECT seq,utc,status,detail_json FROM events WHERE phase='solve' "
                            "AND action='sample' AND target=? ORDER BY seq", (key,)).fetchall()
        if not events or events[-1]["seq"] <= claim["seq"] or not job.get("latest"):
            raise ValueError("awaiting_worker_sample")
        txs = {tx["tx_id"]: tx for tx in db.execute(
            "SELECT tx_id,idempotency_key,status,request_json,checkpoint_ref,resolution FROM transactions "
            "WHERE layer='solve' AND preview_sha256=?", (digest,))}
        retired = {}
        if mode == "steady":
            for tx in txs.values():
                if tx["idempotency_key"] == key and tx["status"] not in ("pending", "committed"):
                    raise ValueError("unbound_worker_sample")
                if tx["status"] == "rolled_back" and tx["idempotency_key"].startswith(key + ":part:"):
                    retired[tx["tx_id"]] = _retried_segment(db, tx, job, claim)
            attempts = anchor["spec"]["solution"]["stages"][0]["monitor"].get("resample_attempts", 2)
            for index, event in enumerate(events):
                if event["status"] == "paused_missing_sample":
                    row = _load(event["detail_json"])
                    if row["tx_id"] not in retired:
                        _resampled(db, job, events, index, row, attempts)
    rows = []
    previous_part = -1
    previous_seq = None
    for event in events:
        row = _load(event["detail_json"])
        tx = txs.get(row["tx_id"])
        if not tx or event["status"] != row["decision"]:
            raise ValueError("unbound_worker_sample")
        if row["tx_id"] in retired:
            start, end = retired[row["tx_id"]]
            if not start < event["seq"] < end:
                raise ValueError("unbound_worker_sample")
            continue
        if tx["status"] not in ("pending", "committed"):
            raise ValueError("unbound_worker_sample")
        if mode == "steady" and row["decision"] == "paused_missing_sample":
            continue
        if mode == "steady" and event["seq"] > claim["seq"]:
            # A resumed journal resets the window exactly once, if it restored any batches.
            if row["window_reset"] is not (previous_seq is not None and previous_seq < claim["seq"]):
                raise ValueError("inconsistent_resume_window")
        previous_seq = event["seq"]
        if not rows or rows[-1]["tx_id"] != row["tx_id"]:
            request = _load(tx["request_json"])
            if mode == "steady":
                part = request["segment"]
                operation = dict(iterate_stage=0, first_batch=len(rows)+1, remaining=row["remaining"]+row["completed"])
                if (type(part) is not int or part <= previous_part or tx["idempotency_key"] != f"{key}:part:{part}"
                        or _encoded(request["operation"]) != _encoded(operation)):
                    raise ValueError("unbound_steady_segment")
                previous_part = part
            else:
                binding = dict(request, layer="solve", run_id=store.run_dir.name, spec_sha256=anchor["spec_sha256"])
                if (tx["idempotency_key"] != key or tx["status"] != "pending"
                        or request["snapshot_sha256"] != anchor["snapshot_file_sha256"]
                        or _encoded(request["patch"]) != _encoded({"solve_spec": True})
                        or compute_preview_sha256(binding) != digest):
                    raise ValueError("unbound_time_transaction")
        rows.append(row)
    if _encoded(job["latest"]) != _encoded(rows[-1]):
        raise ValueError("stale_worker_sample")
    return job, rows, events[-1]["utc"]


def _steady(spec, plan, rows):
    tracker = Convergence.from_spec(spec, 0)
    completed = 0
    for batch, row in enumerate(rows, 1):
        n, last = row["completed"], row["last"]
        if (any(type(row[k]) is not int for k in ("stage", "batch", "completed", "initial_iteration", "remaining"))
                or type(row["window_reset"]) is not bool or row["stage"] != 0
                or row["batch"] != batch or row["initial_iteration"] != completed
                or not 0 < n <= plan["batch_iterations"] or type(last["iter"]) is not int
                or last["iter"] != completed + n or not 0 <= row["remaining"] == plan["budget"] - completed - n):
            raise ValueError("invalid_batch_progress")
        completed += n
        if row["window_reset"]:
            tracker = Convergence.from_spec(spec, 0)
        replay = tracker.sample(last["values"], row["fluxes"], row["age_s"], iteration=completed,
                                measurements=row.get("measurements"))
        if not row["remaining"] and replay["decision"] != "converged":
            replay["reasons"].append("iteration_limit")
        if (_encoded(replay) != _encoded({k: row[k] for k in replay})
                or replay["decision"] == "converged" and batch < len(rows)):
            raise ValueError("inconsistent_steady_monitor")
        if replay["decision"] == "recover":
            tracker = Convergence.from_spec(spec, 0)
    diagnosis = monitor_diagnosis(replay, job_state="running")
    replay.pop("diagnosis")
    info = dict(batches=batch, completed_iterations=completed, planned_iterations=plan["budget"],
                remaining_iterations=row["remaining"], residuals=last["values"],
                residual_limits=plan["residual_limits"], **replay)
    return info, diagnosis


def _transient(store, job, spec):
    _identity(spec)
    history = resolve_confined_path("solve/time_history.jsonl", [store.run_dir])
    summary = transient_summary(store, job, [], spec)
    if not summary or not summary.get("latest") or sha256_file(history) != summary["time_history_sha256"]:
        raise ValueError("inconsistent_transient_history_retry")
    info = dict(summary["progress"], time_history_sha256=summary["time_history_sha256"])
    if info["transaction_status"] != "pending" or info["stage"] != 0:
        raise ValueError("stale_time_transaction")
    return info, dict(state=info["window_reason"], unconverged_steps=info["unconverged_steps"], advisory_only=True)


def _resources(run, limits, row):
    available, reserve = psutil.virtual_memory().available, _host_reserve_bytes()
    free = shutil.disk_usage(run).free
    peak, low, elapsed = row["peak_sampled_rss_bytes"], row["min_free_disk_bytes"], row["elapsed_s"]
    if (any(type(v) is not int or v < 0 for v in (available, free, peak, low)) or peak == 0
            or any(not is_finite_number(v) or v <= 0 for v in
                   (elapsed, limits["max_ram_gb"], limits["max_wall_seconds"], limits["min_free_disk_gb"]))):
        raise ValueError("invalid_resource_sample")
    issues = []
    if available < reserve:
        issues.append("host_memory_reserve_breached")
    if min(free, low) < limits["min_free_disk_gb"] * 1e9:
        issues.append("insufficient_disk")
    if peak > limits["max_ram_gb"] * 1e9:
        issues.append("memory_budget_exceeded")
    if elapsed >= limits["max_wall_seconds"]:
        issues.append("wall_time_exhausted")
    return dict(host=dict(utc=utc_now_z(), available_ram_bytes=available, min_available_ram_bytes=reserve,
                          free_disk_bytes=free), limits=limits, issues=issues,
                worker_sample=dict(elapsed_s=elapsed, peak_sampled_rss_bytes=peak, min_free_disk_bytes=low))


def _observe(args):
    root = Path(args.root).resolve(strict=True)
    if ".." in Path(args.request).parts:
        raise ValueError("invalid_run_path")
    run = resolve_confined_path(args.request, [root], must_exist=True)
    if run.parent.name != "runs" or run == root:
        raise ValueError("existing_project_run_required")
    for suffix in ("", "-wal", "-shm", "-journal"):
        resolve_confined_path(".evidence/state.db"+suffix, [run], must_exist=not suffix)
    snapshot = resolve_confined_path("input/spec-snapshot.json", [run], must_exist=True)
    store = RunStore(run)
    # Keep the same connection open for both reads. A separate writer can
    # roll back a transaction before the worker publishes a new job state.
    with store._connect(write=False) as db:
        version = db.execute("PRAGMA data_version").fetchone()[0]
        result = _sample(store, args.request_sha256)
        if (db.execute("PRAGMA data_version").fetchone()[0] != version
                or sha256_file(snapshot) != args.request_sha256):
            raise ValueError("worker_changed_retry")
        return result


def _sample(store, pin):
    anchor = _snapshot(store, pin)
    spec = anchor["spec"]
    plan, = convergence_plan(spec)
    src, physics = spec["source"], spec["physics"]
    mode = physics["time_mode"]
    if (spec["schema_version"] != 2 or src["dimension"] != 3 or src["coord_unit"] != "m"
            or src.get("scale_factor") not in (None, 1) or physics["turbulence"] != "sst-k-omega"
            or physics["energy"] is not False or spec["regime"]["compressible"] is not False
            or plan["mode"] != mode or (mode, src["kind"], plan["policy"]) not in
            (("steady", "mesh", "joint"), ("transient", "case_data", "time_steps"))):
        raise ValueError("unsupported_network_monitor")
    job, rows, utc = _published(store, anchor, mode)
    info, diagnosis = (_steady(spec, plan, rows) if mode == "steady" else _transient(store, job, spec))
    resources = _resources(store.run_dir, spec["resource_limits"], rows[-1])
    if (store.get_recovery_state() or {}).get("halted") or any(
            tx["status"] != "pending" or tx["idempotency_key"].split(":part:")[0] != job["job_id"]
            for tx in store.has_unresolved_transactions()):
        raise ValueError("unresolved_worker_state")
    now = time.time()
    sample, heartbeat = (datetime.fromisoformat(t.replace("Z", "+00:00")) for t in (utc, job["heartbeat_utc"]))
    # The worker renews a 30 s lease. Its ISO timestamp has one-second resolution.
    if (not sample.tzinfo or not heartbeat.tzinfo or not sample.timestamp() <= heartbeat.timestamp() <= now
            or not is_finite_number(job["lease_until"]) or not now < job["lease_until"] < heartbeat.timestamp()+31
            or psutil.Process(job["pid"]).create_time() != job["process_start"]):
        raise ValueError("stale_worker_lease")
    result = dict(status="ok", run_id=store.run_dir.name, snapshot_sha256=anchor["snapshot_file_sha256"],
                  job_id=job["job_id"], job_state=job["state"], stage=mode, sample_utc=utc,
                  sample_age_s=now-sample.timestamp(), heartbeat_utc=job["heartbeat_utc"],
                  progress=info, diagnosis=diagnosis, resources=resources)
    if resources["issues"]:
        result.update(status="blocked", reason=resources["issues"][0])
    _encoded(result)
    return result


def progress(args) -> dict:
    """Restrict errors to codes. Never expose the worker's complete job or request."""
    try:
        result = _observe(args)
    except (ValueError, TypeError, LookupError, ArithmeticError, AttributeError, AssertionError,
            OSError, RunStoreError, sqlite3.Error, psutil.Error) as exc:
        reason = str(exc) if type(exc) is ValueError and str(exc).isidentifier() else "unverified_worker_progress"
        result = dict(status="blocked", reason=reason)
    return dict(result, advisory_only=True, physical_verdict=Verdict.UNKNOWN.value)

"""Read-only progress from published transient batches. Never stops or qualifies a solve."""
import hashlib
import json
import math

from ..convergence.criteria import validate_step_residuals
from ..convergence.sampling import observed_correlations
from ..convergence.transient import time_reached
from ..convergence.transient_metrics import scalar_metrics, stats_window
from ..security import resolve_confined_path
from ..store import transaction_outcome
from ..tx.spec_compiler import _unique_fields


def _progress(spec, rows):
    index = rows[-1]["stage"]
    if type(index) is not int or index < 0:
        raise ValueError("invalid_transient_stage")
    cfg = spec["solution"]["stages"][index]
    dt, total, cap = cfg["time_step_s"], cfg["num_time_steps"], cfg["max_iter_per_step"]
    tm = cfg.get("transient_monitor") or {}
    stride = cfg.get("batch_time_steps") or tm.get("batch_time_steps") or total
    window = stats_window(tm, dt) if tm else None
    conditions = {spec["bindings"][r]["zone"]: bc for r, bc in spec["boundaries"].items()}
    ports = conditions if tm.get("port_statistics") else None
    steps = inner = active = batches = unconverged = 0
    single_min = single_max = 0
    start = first = previous_iteration = None
    for row in rows:
        if type(row["stage"]) is not int or not 0 <= row["stage"] <= index:
            raise ValueError("invalid_transient_stage")
        if row["stage"] != index:
            if batches:
                raise ValueError("interleaved_stages")
            continue
        chunk = min(stride, total - steps)
        batches += 1
        steps += chunk
        expected = dict(batch=batches, step_count=chunk, steps_parsed=chunk,
                        total_steps_completed=steps, remaining_steps=total-steps)
        t, n = row["flow_time_s"], row["inner_iterations"]
        if (chunk <= 0 or any(type(row[k]) is not int or row[k] != v for k, v in expected.items())
                or type(n) is not int or not chunk <= n <= cap*chunk
                or type(t) not in (int, float) or not math.isfinite(t)
                or type(row["time_step_s"]) not in (int, float) or row["time_step_s"] != dt
                or row["decision"] != ("continue" if steps < total else "time_steps_completed")
                or not isinstance(row["unconverged_steps"], list)
                or len(row["unconverged_steps"]) > chunk
                or any(type(v) is not int or v <= 0 for v in row["unconverged_steps"])
                or len(set(row["unconverged_steps"])) != len(row["unconverged_steps"])
                or row["all_inner_converged"] is not (not row["unconverged_steps"])):
            raise ValueError("inconsistent_time_batch")
        # Legacy progress-only rows predate transcript receipts. A published
        # transcript or an explicit residual record must carry valid evidence.
        if "transcript_sha256" in row or "last_residuals" in row:
            terminal = row["last_residuals"]
            iteration = terminal["iter"]
            if type(iteration) is not int or previous_iteration is not None and iteration != previous_iteration + n:
                raise ValueError("inconsistent_transient_iteration")
            validate_step_residuals(dict(last_residuals=terminal["values"], converged=row["all_inner_converged"]),
                                    spec["solution"]["residual_criteria"])
            previous_iteration = iteration
        if start is None:
            start = t - steps*dt
        if start < -dt*1e-6 or not math.isclose(t, start + steps*dt, rel_tol=1e-9, abs_tol=dt*1e-6):
            raise ValueError("inconsistent_flow_time")
        inner += n
        # One iteration per step is compulsory. Additional iterations can be
        # spread across steps or concentrated up to the per-step cap.
        extra = n - chunk
        single_min += max(0, chunk - extra)
        single_max += chunk - ((extra + cap - 2) // (cap - 1) if cap > 1 else 0)
        unconverged += len(row["unconverged_steps"])
        if window:
            values = scalar_metrics(row["fluxes"], row["measurements"], ports=ports,
                                    required=spec.get("measurements") or {}, conditions=conditions)
            if (not values or row["metrics"] != values
                    or any(type(v) not in (int, float) for v in row["metrics"].values())):
                raise ValueError("unverified_metrics")
            window.observe(time_s=t, inner_converged=row["all_inner_converged"], metrics=values)
            if time_reached(t, window.burn_in_time_s):
                active += 1
                if first is None:
                    first = t
    info = dict(stage=index, batches=batches, completed_steps=steps, planned_steps=total,
                remaining_steps=total-steps, actual_inner_iterations=inner, max_iter_per_step=cap,
                max_inner_iterations=cap*total, batch_steps=stride, flow_time_s=t,
                mean_iterations_per_step=inner/steps,
                single_iteration_steps=dict(minimum=single_min, maximum=single_max),
                unconverged_steps=unconverged, statistical_early_stop=False, rms_convergence_assessed=False)
    if window:
        span = t - first if first is not None else None
        result = window.evaluate()
        reason = result["reason"]
        if reason == "statistically_stationary":
            reason = "half_window_mean_drift_within_tolerance"
        info.update(burn_in_time_s=window.burn_in_time_s, active_samples=active,
                    required_samples=window.min_samples, missing_samples=max(0, window.min_samples-active),
                    observed_span_s=span, required_span_s=window.min_window_s,
                    window_reason=reason, half_windows=result.get("metrics"),
                    correlations=observed_correlations(rows[-active:]) if active else None,
                    partial_half_windows=window.partial_metrics() if "metrics" not in result else None)
    return info


def _encoded(row):
    # Python dict equality treats True and 1 as equivalent. The ledger does not.
    return json.dumps(row, sort_keys=True, allow_nan=False)


def _published(store, job, rows, spec):
    if not spec:
        raise ValueError("unverified_spec")
    tx_id = job["latest"]["tx_id"]
    with store._connect() as db:
        if not db.in_transaction:
            db.execute("BEGIN")
        current = db.execute("SELECT value_json FROM run_kv WHERE key='solve_job'").fetchone()
        live = json.loads(current["value_json"], object_pairs_hook=_unique_fields)
        if any(_encoded(live.get(k)) != _encoded(job.get(k)) for k in
               ("job_id", "state", "latest", "generation", "preview_sha256")):
            raise ValueError("stale_worker_state")
        tx = db.execute("SELECT status,resolution,checkpoint_ref,error_json FROM transactions WHERE tx_id=? AND layer='solve' "
                        "AND idempotency_key=? AND preview_sha256=?",
                        (tx_id, job["job_id"], job["preview_sha256"])).fetchone()
        if not tx:
            raise ValueError("unbound_time_transaction")
        events = []
        for event in db.execute("SELECT status,detail_json FROM events WHERE phase='solve' AND action='sample' "
                                "AND target=? ORDER BY seq", (job["job_id"],)):
            sample = json.loads(event["detail_json"], object_pairs_hook=_unique_fields)
            if "total_steps_completed" in sample:
                events.append((event["status"], sample))
    if not rows or len(events) != len(rows):
        raise ValueError("unpublished_history")
    metadata = {"tx_id", "elapsed_s", "peak_sampled_rss_bytes", "min_free_disk_bytes"}
    for (status, sample), row in zip(events, rows, strict=True):
        record = {k: v for k, v in sample.items() if k not in metadata}
        if sample["tx_id"] != tx_id or status != row["decision"] or _encoded(record) != _encoded(row):
            raise ValueError("sample_mismatch")
    if _encoded(job.get("latest")) != _encoded(sample):
        raise ValueError("stale_history")
    receipt = dict(transaction_status=tx["status"], transaction_outcome=transaction_outcome(tx), tx_id=tx_id)
    if receipt["transaction_outcome"] not in {"pending", "committed"}:
        return dict(receipt, reason="unverified_time_transaction")
    return dict(_progress(spec, rows), **receipt)


def transient_summary(store, job, stages, spec):
    path = store.run_dir / "solve/time_history.jsonl"
    if not path.is_file():
        if job and "total_steps_completed" in (job.get("latest") or {}):
            return dict(sample_count=None, latest=None, tail=[],
                        progress=dict(advisory_only=True, reason="missing_transient_history"))
        return None
    # Hash exactly the bytes parsed, even if another batch finishes during this call.
    data = resolve_confined_path(path, [store.run_dir], must_exist=True).read_bytes()
    tr = next((s for s in reversed(stages) if s.get("mode") == "transient"), {})
    info = dict(time_history_rel_path="solve/time_history.jsonl", time_history_sha256=hashlib.sha256(data).hexdigest(),
                cfl_check=tr.get("cfl_check"), stats_window=tr.get("stats_window"), spectral_stats=tr.get("spectral_stats"))
    try:
        rows = [json.loads(line, object_pairs_hook=_unique_fields) for line in data.splitlines() if line.strip()]
        if job:
            progress = _published(store, job, rows, spec)
            info["progress"] = dict(progress, advisory_only=True, job_state=job["state"], source="worker_samples")
            if "reason" in progress:
                return dict(info, sample_count=None, latest=None, tail=[], stats_window=None, spectral_stats=None)
        return dict(info, sample_count=len(rows), latest=rows[-1] if rows else None, tail=rows[-5:])
    except (KeyError, IndexError, ValueError, TypeError, OverflowError, AttributeError):
        return dict(info, sample_count=None, latest=None, tail=[], stats_window=None, spectral_stats=None,
                    progress=dict(advisory_only=True, reason="incomplete_or_inconsistent_transient_history"))

"""Estimate the next paired time level from a completed, pinned transient solution."""
from datetime import datetime
import json
import math

from ..post.internal_flow import _load
from ..post.transient_flow import _identity
from ..tx.spec_compiler import _unique_fields
from .workflow import _stride


def _positive(value):
    return type(value) in (int, float) and 0 < value < math.inf


def _history(store, job):
    # The progress projection contains only the latest sample. Use the durable sequence.
    with store._connect() as db:
        events = db.execute(
            "SELECT utc,action,status,detail_json FROM events "
            "WHERE phase='solve' AND target=? ORDER BY seq", (job["job_id"],)
        ).fetchall()
    actions = [(e["action"], e["status"]) for e in events]
    if (type(job["generation"]) is not int or job["generation"] != 1 or len(events) < 5 or actions[:2] != [
            ("solve_job:submit", "queued"), ("solve_job:claim", "running")]
            or actions[-1] != ("solve_job:completed", "completed")
            or any(e["action"] != "sample" for e in events[2:-1])):
        raise ValueError("requires_uninterrupted_time_level")
    rows = [json.loads(e["detail_json"], object_pairs_hook=_unique_fields) for e in events[2:-1]]
    if (job["latest"] != rows[-1] or job["updated_utc"] != events[-1]["utc"]
            or any(row["decision"] != event["status"] for row, event in zip(rows, events[2:-1]))):
        raise ValueError("progress_event_mismatch")
    start, finish = (datetime.fromisoformat(events[idx]["utc"].replace("Z", "+00:00")) for idx in (1, -1))
    if start.tzinfo is None or finish.tzinfo is None:
        raise ValueError("unverified_worker_clock")
    return rows, (finish - start).total_seconds()


def estimate(rows, batches, tx_id, wall, limits):
    """Keep startup and final checks fixed. Treat batch work and the remaining interval separately."""
    if (len(rows) != len(batches) or len(rows) < 2 or not _positive(wall)
            or not _positive(limits["max_wall_seconds"]) or not _positive(limits["max_ram_gb"])):
        raise ValueError("incomplete_worker_clock")
    previous = 0.
    increments = []
    for i, (row, original) in enumerate(zip(rows, batches), 1):
        if (row["tx_id"] != tx_id or type(row["batch"]) is not int or row["batch"] != i
                or type(row["stage"]) is not int or row["stage"] != 0
                or row["decision"] != ("continue" if i < len(rows) else "time_steps_completed")
                or {k: v for k, v in row.items() if k not in
                    {"tx_id", "elapsed_s", "peak_sampled_rss_bytes", "min_free_disk_bytes"}} != original
                or not all(_positive(row[k]) for k in ("elapsed_s", "batch_elapsed_s",
                                                        "peak_sampled_rss_bytes", "min_free_disk_bytes"))
                or any(type(row[k]) is not int or row[k] <= 0 for k in ("step_count", "inner_iterations"))):
            raise ValueError("unverified_progress_sample")
        interval = row["elapsed_s"] - previous
        if interval < row["batch_elapsed_s"]:
            raise ValueError("inconsistent_worker_clock")
        if i > 1 and (row["peak_sampled_rss_bytes"] < rows[i-2]["peak_sampled_rss_bytes"]
                      or row["min_free_disk_bytes"] > rows[i-2]["min_free_disk_bytes"]):
            raise ValueError("inconsistent_resource_samples")
        increments.append((interval, row["batch_elapsed_s"], row["step_count"], row["inner_iterations"]))
        previous = row["elapsed_s"]
    if wall < previous:
        raise ValueError("inconsistent_worker_clock")
    fixed = wall - previous + increments[0][0] - increments[0][1]
    n = len(increments) - 1

    def project(window):
        elapsed, active, steps, iterations = map(math.fsum, zip(*window))
        count = len(window)
        outside = (elapsed - active) / count
        cost = fixed + 2 * increments[0][1] + n * (outside + 2 * active / count)
        if not _positive(cost):
            raise ValueError("nonfinite_worker_projection")
        return dict(intervals=count, mean_interval_s=elapsed / count, mean_batch_s=active / count,
                    mean_outside_batch_s=outside, inner_iterations_per_step=iterations / steps,
                    projected_wall_s=cost, max_wall_margin_s=limits["max_wall_seconds"] - cost)

    full = project(increments[1:])
    late = project(increments[-math.ceil(n / 5):])
    peak = max(row["peak_sampled_rss_bytes"] for row in rows)
    return dict(observed_wall_s=wall, batches=len(rows), startup_first_sample_and_final_overhead_s=fixed,
                assumed_batch_cost_factor=2,
                peak_sampled_rss_bytes=peak, min_free_disk_bytes=min(row["min_free_disk_bytes"] for row in rows),
                prior_peak_within_next_limit=peak <= limits["max_ram_gb"] * 1e9,
                max_wall_seconds=limits["max_wall_seconds"], full=full, last_fifth=late,
                timeout_risk=any(v["max_wall_margin_s"] < 0 for v in (full, late)))


def time_advisory(previous, target):
    """Caller has already verified the paired clocks. Recheck equal work settings before extrapolating."""
    _, store, anchor, receipt, source, job, _ = _load(previous)
    spec = anchor["spec"]
    first, = spec["solution"]["stages"]
    second, = target["solution"]["stages"]
    if (_identity(spec) != _identity(target)
            or not math.isclose(first["time_step_s"] / 2, second["time_step_s"], rel_tol=1e-12)
            or first["num_time_steps"] * 2 != second["num_time_steps"]
            or _stride(first) * 2 != _stride(second)):
        raise ValueError("unpaired_time_levels")
    info = dict(previous_run=previous.name, source_transaction=source["tx_id"],
                requested_cores=spec["resource_limits"]["max_cores"])
    if info["requested_cores"] != target["resource_limits"]["max_cores"]:
        return dict(info, status="unavailable", reason="core_limit_changed")
    try:
        rows, wall = _history(store, job)
        stage, = receipt["stages"]
        n = first["num_time_steps"]
        batch = _stride(first)
        if (stage["steps_completed"] != n or n % batch or len(rows) != n // batch
                or any(row["step_count"] != batch
                       or row["total_steps_completed"] != (k + 1) * batch
                       or row["time_step_s"] != first["time_step_s"] for k, row in enumerate(rows))):
            raise ValueError("incomplete_worker_clock")
        forecast = estimate(rows, stage["batches"], source["tx_id"], wall, target["resource_limits"])
    except (KeyError, ValueError, TypeError, OverflowError):
        return dict(info, status="unavailable", reason="incomplete_or_inconsistent_worker_history")
    return dict(info, status="advisory", **forecast)

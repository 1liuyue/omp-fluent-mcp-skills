"""Estimate the additional storage of a frozen run from an explicit verified reference."""
from __future__ import annotations

import math
from pathlib import Path
import shutil

from ..post.solve_evidence import verified_solution
from ..security import resolve_confined_path
from ..store import RunStore, sha256_file
from ..tx.case_spec_ir import is_finite_number
from .manager import verify_live_project


def _positive_count(value):
    if type(value) is not int or value <= 0:
        raise ValueError("missing_positive_storage_count")
    return value


def _schedule(spec):
    """Single-stage storage model. Include a setup pair for segmented steady runs."""
    stages = spec["solution"]["stages"]
    if len(stages) != 1 or spec.get("udf") or spec.get("study_point") or spec.get("figures"):
        raise ValueError("unmodelled_storage_artifacts")
    stage = stages[0]
    if stage.get("transient_monitor") and not stage.get("monitor"):
        tm = stage["transient_monitor"]
        stride = _positive_count(stage.get("batch_time_steps", tm["batch_time_steps"]))
        count = math.ceil(_positive_count(stage["num_time_steps"]) / stride)
        # The transient writer saves at most three distinct intermediate quartiles.
        return count, min(count - 1, 3), min(count - 1, 3)
    policy = stage.get("monitor")
    if not policy or policy.get("recovery") or stage.get("time_step_s"):
        raise ValueError("unsupported_storage_schedule")
    count = math.ceil(_positive_count(stage["iterations"]) / _positive_count(policy["batch_iterations"]))
    normal = math.ceil(count / _positive_count(policy["segment_batches"]))
    # A pathology or a resample can force the worker to save on every batch.
    return count, 1 + normal, 1 + count


def _forecast(spec, reference, *, pair_bytes, other_bytes, reference_batches, free_bytes):
    if (spec["physics"] != reference["physics"] or spec["source"]["kind"] != reference["source"]["kind"]
            or spec["source"]["dimension"] != reference["source"]["dimension"]):
        raise ValueError("incompatible_storage_reference")
    _schedule(reference)
    batches, checkpoints, frequent = _schedule(spec)
    cells = _positive_count(spec["source"]["cell_count"])
    reference_cells = _positive_count(reference["source"]["cell_count"])
    reserve = spec["resource_limits"].get("min_free_disk_gb")
    if not is_finite_number(reserve) or reserve < 0:
        raise ValueError("invalid_disk_reserve")
    reserve_bytes = math.ceil(reserve * 1e9)
    pair = math.ceil(_positive_count(pair_bytes) * cells / reference_cells)
    other = math.ceil(_positive_count(other_bytes) * max(1, batches / _positive_count(reference_batches)))
    normal = (1 + checkpoints) * pair + other
    burst = (1 + frequent) * pair + other
    return dict(scope="estimated_additional_run_files", batches=batches, estimated_pair_bytes=pair,
                estimated_other_bytes=other, normal_checkpoints=checkpoints, frequent_checkpoints=frequent,
                estimated_bytes=normal, frequent_save_bytes=burst, free_bytes=free_bytes,
                reserve_bytes=reserve_bytes, fits_normal=free_bytes >= reserve_bytes + normal,
                fits_frequent=free_bytes >= reserve_bytes + burst,
                exclusions=["external_solver_scratch", "other_writers", "retries", "compression_variation"])


def _history_bytes(run, stage, *, transient):
    def size(rel, expected):
        path = resolve_confined_path(run / rel, [run / "solve"], must_exist=True)
        if not expected or sha256_file(path) != expected:
            raise ValueError("storage_reference_file_changed")
        return path.stat().st_size

    # The two worker routes use different keys for the signed batch transcript.
    key = "transcript_sha256" if transient else "sha256"
    total = sum(size(row["transcript"], row.get(key)) for row in stage["batches"])
    if transient:
        total += size("solve/time_history.jsonl", stage.get("time_history_sha256"))
    return total


def recheck_disk(run_dir, reference_dir, preflight):
    """Remeasure both frozen runs inside the execution slot before claiming a queued job."""
    current = plan_disk(run_dir, reference_dir)
    volatile = {"fits_normal", "fits_frequent", "free_bytes"}
    if (not isinstance(preflight, dict) or preflight.keys() != current.keys()
            or any(preflight[k] != v for k,v in current.items() if k not in volatile)):
        raise ValueError("stale_storage_plan")
    return dict(current, preflight_free_bytes=preflight["free_bytes"])


def plan_disk(run_dir, reference_dir):
    """No implicit discovery. A forecast is neither a reservation nor a measured peak."""
    run = RunStore(Path(run_dir).resolve(strict=True))
    ref = RunStore(Path(reference_dir).resolve(strict=True))
    if run.run_dir == ref.run_dir or not run.db_path.is_file() or not ref.db_path.is_file():
        raise ValueError("distinct_frozen_runs_required")
    def checked(store):
        anchor = store.verify_spec_snapshot_integrity()
        verify_live_project(store, anchor)
        if store.has_unresolved_transactions():
            raise ValueError("unresolved_storage_reference_or_target")
        return anchor

    target, anchor = checked(run), checked(ref)
    job = ref.get_kv("solve_job")
    receipt, source = verified_solution(ref, verify_fields=True)
    if not job or job.get("state") != "completed" or job.get("detail") != source["tx_id"]:
        raise ValueError("unverified_storage_reference")
    if len(receipt["stages"]) != 1:
        raise ValueError("single_reference_stage_required")
    batches = len(receipt["stages"][0]["batches"])
    final = ref.run_dir / "solve" / "final"
    pair = sum((final / f"final.{kind}.h5").stat().st_size for kind in ("cas", "dat"))
    # Measure the receipt, history and logs separately from the field files.
    other = (final / "reload-receipt.json").stat().st_size
    other += _history_bytes(ref.run_dir, receipt["stages"][0],
                            transient=anchor["spec"]["physics"]["time_mode"] == "transient")
    return dict(run_id=run.run_dir.name, reference_id=ref.run_dir.name,
                snapshot_sha256=target["snapshot_file_sha256"], reference_receipt_sha256=source["receipt_sha256"],
                **_forecast(target["spec"], anchor["spec"], pair_bytes=pair, other_bytes=other,
                            reference_batches=batches, free_bytes=shutil.disk_usage(run.run_dir).free))

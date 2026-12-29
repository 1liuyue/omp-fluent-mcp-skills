"""Frozen dual-time schedule, transcript continuity, sampling and checkpoint policy."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass
import json
import math
from pathlib import Path
import time
from typing import Any

from omp_platform.convergence.transient import (
    TransientSample,
    check_cfl_budget,
    compute_time_series_stats,
)
from omp_platform.convergence import transient_metrics
from omp_platform.post.trn_parser import parse_transient_trn
from omp_platform.store import sha256_file, utc_now
from omp_platform.verdicts import Verdict


@dataclass(frozen=True, slots=True, kw_only=True)
class TransientIO:
    flow_time: Callable[[], float]
    inventory: Callable[[], dict]
    iterate: Callable[[Path, float, int, int], float]
    reports: Callable[[], AbstractContextManager]
    measurements: Callable[[], dict]
    energy_options: Callable[[], dict]
    verify: Callable[[str, bool], None]


def _checkpoint_batches(total_steps: int, batch_steps: int) -> set[int]:
    """Bound intermediate Case/Data pairs independently of sampling frequency."""
    batches = (total_steps + batch_steps - 1) // batch_steps
    return {i * batches // 4 for i in (1, 2, 3)} - {0}


def _storage_rate(rows, formulation):
    """Compare terminal flux with the time derivative on the same physical step."""
    if not rows:
        return {}
    count = 2 if formulation == "first-order-implicit" else 3
    tail = rows[-count:]
    if len(tail) != count or any(r["step_count"] != 1 for r in tail[1:]):
        return {}
    dt = tail[-1]["time_step_s"]
    weights = [-1., 1.] if count == 2 else [.5, -2., 1.5]
    result = {"time_window_s": (count - 1) * dt, "formulation": formulation}
    for key, rate in (("mass_kg", "storage_rate_kg_s"), ("energy_j", "storage_energy_rate_w")):
        if all(key in r["inventory"] for r in tail):
            result[rate] = math.fsum(w * r["inventory"][key] for w, r in zip(weights, tail, strict=True)) / dt
    return result


def run_transient(
    io: TransientIO,
    params: dict[str, Any],
    settings: dict[str, Any],
    index: int,
    guard: Any,
    methods: dict[str, Any],
    stages: list[dict[str, Any]],
    *,
    run_dir: Path,
    checkpoint: Callable[[str], str] | None,
    final: bool = False,
) -> dict[str, Any]:
    """Execute a transient dual-time-stepping stage in bounded `batch_time_steps` segments.

    Guarantees:
    - Never uses steady `monitor` or overrides `iterations` to slice transient runs.
    - Runs optional pre-flight `check_cfl_budget` and fails closed when `max_cfl` is exceeded.
    - Parses every batch transcript via `parse_transient_trn` and fails closed on divergence/NaN.
    - Persists every batch sample to `<run_dir>/solve/time_history.jsonl` with SHA-256 receipt.
    - Evaluates `TransientStatsWindow` and `compute_time_series_stats` (mean, RMS, FFT/Strouhal).
    """
    dt = float(params["time_step_s"])
    total_steps = int(params["num_time_steps"])
    max_iter_per_step = int(params["max_iter_per_step"])
    if not math.isfinite(dt) or dt <= 0 or total_steps <= 0 or max_iter_per_step <= 0:
        raise ValueError("transient stage requires finite positive time_step_s, num_time_steps, and max_iter_per_step")

    tm = params.get("transient_monitor") or {}
    cfl_check: dict[str, Any] | None = None
    if tm.get("max_cfl") is not None:
        cfl_check = check_cfl_budget(
            dt_s=dt,
            velocity_m_s=float(tm["characteristic_velocity_m_s"]),
            min_cell_size_m=float(tm["min_cell_size_m"]),
            max_cfl=float(tm["max_cfl"]),
        )
        if cfl_check["verdict"] != Verdict.EVIDENCE_COMPLETE.value:
            raise ValueError(
                f"cfl_budget_exceeded:cfl={cfl_check['cfl']:.4g}>max={cfl_check['max_cfl']:.4g}"
            )

    batch_steps = int(params.get("batch_time_steps") or tm.get("batch_time_steps") or total_steps)
    if batch_steps <= 0:
        raise ValueError("batch_time_steps must be positive")
    checkpoint_batches = _checkpoint_batches(total_steps, batch_steps)

    guard()
    base_dir = run_dir.resolve()
    batch_dir = base_dir / "solve" / guard.tx_id
    batch_dir.mkdir(parents=True, exist_ok=True)
    history_path = base_dir / "solve" / "time_history.jsonl"

    window = transient_metrics.stats_window(tm, dt) if tm else None
    ports = settings["conditions"] if tm.get("port_statistics") else None

    start_time = io.flow_time()
    initial_inventory = io.inventory()
    previous_time = start_time
    previous_step = None
    actual_iterations = 0
    remaining = total_steps
    completed_steps = 0
    batch_rows: list[dict[str, Any]] = []
    samples: list[TransientSample] = []
    last_residuals: dict[str, Any] | None = None
    all_steps_converged = True
    pathology: list[dict[str, Any]] = []

    if history_path.exists() and not any(st.get("mode") == "transient" for st in stages):
        raise ValueError("existing_transient_history")
    # Native report setup is expensive. Remove temporary definitions before
    # every Case/Data export, including when a stage is interrupted.
    with ExitStack() as reports:
        sample_fluxes = None
        while remaining > 0:
            chunk = min(remaining, batch_steps)
            batch_idx = len(batch_rows) + 1
            transcript = batch_dir / f"transient-stage-{index}-batch-{batch_idx}.trn"
            start_mono = time.monotonic()
            observed_dt = io.iterate(transcript, dt, chunk, max_iter_per_step)
            elapsed_s = time.monotonic() - start_mono

            parsed = parse_transient_trn(
                transcript, max_iter_per_step=max_iter_per_step, previous_residuals=last_residuals,
            )
            for reason in ("negative_cell_volume", "license_lost"):
                if reason in parsed["fatal_signals"]:
                    raise ValueError(reason)
            if parsed["non_finite_row_count"] > 0 or "negative_residual" in parsed["iteration_evidence_errors"]:
                raise ValueError("nan_or_inf")
            if parsed["fatal_signals"] or parsed["divergence_flags"]:
                raise ValueError("divergence")
            if any(step["flow_time_s"] is None for step in parsed["steps"]):
                raise ValueError("incomplete_transient_transcript")
            if parsed["iteration_evidence_errors"]:
                raise ValueError("invalid_transient_iteration_evidence:" + parsed["iteration_evidence_errors"][0])
            if type(observed_dt) not in (int, float) or observed_dt != dt:
                raise ValueError("transient_time_step_mismatch")
            if parsed["time_step_count"] != chunk:
                raise ValueError("transient_step_count_mismatch")
            from omp_platform.convergence.criteria import validate_step_residuals
            for step in parsed["steps"]:
                if "residual_criteria" in settings:
                    validate_step_residuals(step, settings["residual_criteria"])
                if not 0 < step["inner_iterations"] <= max_iter_per_step:
                    raise ValueError("invalid_transient_inner_iterations")
                actual_iterations += step["inner_iterations"]
                if previous_step is not None and step["step_index"] != previous_step + 1:
                    raise ValueError("transient_step_index_mismatch")
                previous_step = step["step_index"]
                t = step["flow_time_s"]
                if t is None or t <= previous_time or not math.isclose(t, previous_time + dt, rel_tol=1e-5, abs_tol=dt * 1e-5):
                    raise ValueError("transient_flow_time_mismatch")
                previous_time = t

            flow_time_s = io.flow_time()
            expected_time = start_time + (completed_steps + chunk) * dt
            if not math.isclose(flow_time_s, expected_time, rel_tol=1e-9, abs_tol=dt * 1e-6):
                raise ValueError("transient_solver_time_mismatch")
            if parsed["last_coupled_residuals"] is not None:
                last_residuals = parsed["last_coupled_residuals"]
            if not parsed["all_steps_converged"]:
                all_steps_converged = False
            if parsed["pathology_warnings"]:
                pathology.append(parsed["pathology_warnings"])

            if sample_fluxes is None:
                sample_fluxes = reports.enter_context(io.reports())
            fluxes = sample_fluxes()
            meas_vals: dict[str, Any] = {}
            if settings.get("measurements"):
                meas_vals = io.measurements()
            scalar_metrics = transient_metrics.scalar_metrics(
                fluxes, meas_vals, ports=ports, required=settings.get("measurements"),
                conditions=settings.get("conditions"),
            )

            completed_steps += chunk
            remaining -= chunk

            sample = TransientSample(
                time_s=flow_time_s,
                inner_converged=bool(parsed["all_steps_converged"]),
                metrics=scalar_metrics,
            )
            samples.append(sample)
            if window is not None:
                window.observe(
                    time_s=flow_time_s,
                    inner_converged=sample.inner_converged,
                    metrics=scalar_metrics,
                )

            record = {
                "stage": index,
                "batch": batch_idx,
                "decision": "continue" if remaining else "time_steps_completed",
                "inventory": io.inventory(),
                "fluxes": fluxes,
                "inner_iterations": parsed["residual_row_count"],
                "repeated_initial_rows": parsed["repeated_initial_rows"],
                "step_count": chunk,
                "steps_parsed": parsed["time_step_count"],
                "total_steps_completed": completed_steps,
                "remaining_steps": remaining,
                "time_step_s": observed_dt,
                "flow_time_s": flow_time_s,
                "all_inner_converged": bool(parsed["all_steps_converged"]),
                "unconverged_steps": parsed["unconverged_steps"],
                "last_residuals": parsed["last_coupled_residuals"],
                "measurements": meas_vals,
                "metrics": scalar_metrics,
                "batch_elapsed_s": elapsed_s,
                "transcript": transcript.relative_to(base_dir).as_posix(),
                "transcript_sha256": sha256_file(transcript),
                "utc": utc_now(),
            }
            if settings["physics"].get("viscous_heating"):
                options = io.energy_options()
                if options != methods["settings_audit"][-1]["observed_setup"]["energy_options"]:
                    raise ValueError("transient_energy_options_drift")
                record["energy_options"] = options
            guard()
            with history_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, allow_nan=False) + "\n")
            batch_rows.append(record)

            guard.publish(record)

            if remaining > 0 and checkpoint is not None and batch_idx in checkpoint_batches:
                reports.close()
                sample_fluxes = None
                guard()
                checkpoint(f"{guard.tx_id}-transient-s{index}-b{batch_idx}")

    io.verify(f"stage_{index}_end", final)

    stats_window = window.evaluate() if window is not None else None
    spectral_stats: dict[str, Any] | None = None
    fft_key = tm.get("fft_measurement")
    if not fft_key and settings.get("measurements"):
        for mname, mcfg in settings["measurements"].items():
            if isinstance(mcfg, dict) and mcfg.get("kind") == "force":
                fft_key = mname
                break
    if fft_key and samples and any(fft_key in s.metrics for s in samples):
        char_len = (settings.get("reference_values") or {}).get("length_m")
        char_vel = tm.get("characteristic_velocity_m_s") or (settings.get("reference_values") or {}).get("velocity_m_s")
        spectral_stats = compute_time_series_stats(
            samples,
            fft_key,
            burn_in_time_s=float(tm.get("burn_in_time_s", 0.0)),
            characteristic_length_m=float(char_len) if char_len else None,
            characteristic_velocity_m_s=float(char_vel) if char_vel else None,
        )

    # A fixed-density fluid in a fixed volume has constant mass. Require two
    # independent volume readings even on that route, including batched steps.
    formulation = params.get("transient_formulation") or settings["physics"].get("transient_formulation", "second-order-implicit")
    storage = _storage_rate(batch_rows, formulation)
    material = settings.get("material", {})
    if not storage and material.get("density_kg_m3") and material.get("density_law", "constant") == "constant" and len(batch_rows) >= 2:
        a, b = batch_rows[-2:]
        if "mass_kg" in a["inventory"] and "mass_kg" in b["inventory"]:
            elapsed = b["flow_time_s"] - a["flow_time_s"]
            storage = {"time_window_s": elapsed, "formulation": "constant-density-fixed-domain",
                       "storage_rate_kg_s": (b["inventory"]["mass_kg"] - a["inventory"]["mass_kg"]) / elapsed}
    history_sha = sha256_file(history_path)
    for prior in stages:
        if prior.get("time_history_rel_path") == "solve/time_history.jsonl":
            prior["time_history_sha256"] = history_sha
    return {
        "mode": "transient",
        "transient_storage": storage,
        "time_step_s": batch_rows[-1]["time_step_s"],
        "steps_completed": completed_steps,
        "completed": actual_iterations,
        "flow_time_start_s": start_time,
        "initial_inventory": initial_inventory,
        "flow_time_end_s": batch_rows[-1]["flow_time_s"],
        "all_steps_converged": all_steps_converged,
        "last": last_residuals,
        "batches": batch_rows,
        "stop": "time_steps_completed",
        "time_history_rel_path": history_path.relative_to(base_dir).as_posix(),
        "time_history_sha256": history_sha,
        "cfl_check": cfl_check,
        "stats_window": stats_window,
        "spectral_stats": spectral_stats,
        "pathology": pathology,
    }

"""Dedicated transient dual-time-stepping batch runner with time_history.jsonl, CFL check, and FFT."""
from __future__ import annotations

from contextlib import ExitStack
import json
import math
from pathlib import Path
import time
from typing import Any

from omp_platform.convergence.transient import (
    TransientSample,
    TransientStatsWindow,
    check_cfl_budget,
    compute_time_series_stats,
)
from omp_platform.post.trn_parser import parse_transient_trn
from omp_platform.store import sha256_file, utc_now
from omp_platform.tx.execution_plan import dual_time_parameters

from .measurements import evaluate_measurements
from .shared_physics import energy_options
from .vof_monitors import phase_sample
from .steady import iteration_transcript, surface_reports, verify_settings


def _checkpoint_batches(total_steps: int, batch_steps: int) -> set[int]:
    """Bound intermediate Case/Data pairs independently of sampling frequency."""
    batches = (total_steps + batch_steps - 1) // batch_steps
    return {i * batches // 4 for i in (1, 2, 3)} - {0}


def _read_flow_time(session: Any, parsed: dict[str, Any]) -> float:
    if parsed.get("flow_time_end_s") is not None:
        ft = float(parsed["flow_time_end_s"])
        if math.isfinite(ft):
            return ft
    if hasattr(session, "rp_vars"):
        try:
            ft = float(session.rp_vars("flow-time"))
            if math.isfinite(ft):
                return ft
        except Exception:  # noqa: BLE001
            pass
    raise ValueError("missing_transient_flow_time")


def _inventory(session, settings, *, cross_check=False):
    """Obtain independent SI inventories on the fixed fluid domain."""
    zones = settings.get("regions")
    if not zones:
        return {"unavailable": "missing_fluid_zones"}
    # PyFluent validates string locations against the top-level cell-zone
    # groups. Pass the actual fluid children so a zone name cannot be
    # mistaken for a group or a boundary with the same name.
    try:
        fluid = session.settings.setup.cell_zone_conditions.fluid
        locations = [fluid[zone] for zone in zones]
    except Exception as exc:
        return {"unavailable": "fluid_zone_lookup:" + type(exc).__name__}
    values = {}
    fields = {"mass_kg": "Density"}
    if settings["physics"]["energy"]:
        # rho*E = rho*H_total - p_abs, for a stationary control volume.
        fields["energy_j"] = "Density * SpecificTotalEnthalpy - AbsolutePressure"
        if cross_check:
            fields.update(enthalpy_j="Density * SpecificTotalEnthalpy", pressure_volume_j="AbsolutePressure")
    if cross_check:
        fields["volume_m3"] = "1"
    for field, expression in fields.items():
        try:
            raw = session.fields.reduction.volume_integral(expression=expression, locations=locations)
        except Exception as exc:
            # Some hosts do not expose every reduction or field. Preserve UNKNOWN.
            values[field + "_unavailable"] = type(exc).__name__
            continue
        if isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
            raise ValueError(f"invalid_inventory:{field}")
        if field in ("mass_kg", "volume_m3") and raw <= 0:
            raise ValueError(f"nonpositive_inventory:{field}")
        values[field] = float(raw)
    return values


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


def _extract_scalar_metrics(fluxes: dict[str, Any], measurements: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    mass_flows = [
        float(v["mass_flow_kg_s"])
        for v in fluxes.values()
        if isinstance(v, dict) and "mass_flow_kg_s" in v and math.isfinite(float(v["mass_flow_kg_s"]))
    ]
    if mass_flows:
        out["net_mass_flow_kg_s"] = math.fsum(mass_flows)
    for mname, mval in measurements.items():
        if isinstance(mval, (int, float)) and not isinstance(mval, bool) and math.isfinite(float(mval)):
            out[mname] = float(mval)
        elif isinstance(mval, dict) and "value" in mval:
            val = mval["value"]
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                out[mname] = float(val)
    return out


def run_transient_stage(
    backend: Any,
    session: Any,
    params: dict[str, Any],
    settings: dict[str, Any],
    index: int,
    guard: Any,
    methods: dict[str, Any],
    stages: list[dict[str, Any]],
    *,
    run_dir: Path | None = None,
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
    if dt <= 0 or total_steps <= 0 or max_iter_per_step <= 0:
        raise ValueError("transient stage requires positive time_step_s, num_time_steps, and max_iter_per_step")

    tm = params.get("transient_monitor") or {}
    cfl_check: dict[str, Any] | None = None
    if tm.get("max_cfl") is not None:
        cfl_check = check_cfl_budget(
            dt_s=dt,
            velocity_m_s=float(tm["characteristic_velocity_m_s"]),
            min_cell_size_m=float(tm["min_cell_size_m"]),
            max_cfl=float(tm["max_cfl"]),
        )
        if cfl_check["verdict"] != "EVIDENCE-COMPLETE":
            raise ValueError(
                f"cfl_budget_exceeded:cfl={cfl_check['cfl']:.4g}>max={cfl_check['max_cfl']:.4g}"
            )

    batch_steps = int(params.get("batch_time_steps") or tm.get("batch_time_steps") or total_steps)
    if batch_steps <= 0:
        raise ValueError("batch_time_steps must be positive")
    checkpoint_batches = _checkpoint_batches(total_steps, batch_steps)

    base_dir = run_dir
    if base_dir is None and hasattr(guard, "store") and guard.store is not None:
        base_dir = guard.store.run_dir
    if base_dir is None:
        base_dir = getattr(backend, "_explicit_work_dir", None)
    if base_dir is None:
        raise ValueError("transient_stage_requires_run_dir")
    base_dir = Path(base_dir).resolve()

    tx_tag = getattr(guard, "tx_id", None) or f"stage-{index}"
    batch_dir = base_dir / "solve" / tx_tag
    batch_dir.mkdir(parents=True, exist_ok=True)
    history_path = base_dir / "solve" / "time_history.jsonl"
    history_path.parent.mkdir(parents=True, exist_ok=True)

    window: TransientStatsWindow | None = None
    if tm:
        min_samples = int(tm.get("min_samples", 4))
        min_window_s = float(tm.get("min_window_s") or max(dt * max(1, min_samples - 1), dt))
        window = TransientStatsWindow(
            burn_in_time_s=float(tm.get("burn_in_time_s", 0.0)),
            min_window_s=min_window_s,
            min_samples=min_samples,
            mean_rel_tol=float(tm.get("mean_rel_tol", 0.01)),
            mean_abs_tol=float(tm.get("mean_abs_tol", 1e-6)),
        )

    sol = session.settings.solution
    start_time = _read_flow_time(session, {})
    phase_history = params.get("phase_history")
    if settings.get("vof"):
        if (not phase_history or batch_steps != 1 or start_time != 0.0
                or params.get("transient_formulation") != "first-order-implicit"
                or phase_history["dual_time_iterate"] != dual_time_parameters(1, max_iter_per_step)):
            raise ValueError("transient_vof_requires_per_step_contract")
        if history_path.exists():
            raise ValueError("existing_transient_history")
        initial_inventory, _ = phase_sample(session, settings, guard, write=True)
    else:
        if phase_history is not None:
            raise ValueError("unexpected_phase_history")
        initial_inventory = _inventory(session, settings)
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
    journal = getattr(guard, "journal", None)

    if history_path.exists() and not any(st.get("mode") == "transient" for st in stages):
        raise ValueError("existing_transient_history")
    # Native report setup is expensive. Remove temporary definitions before
    # every Case/Data export, including when a stage is interrupted.
    with ExitStack() as reports:
        sample_fluxes = None
        while remaining > 0:
            guard()
            chunk = min(remaining, batch_steps)
            batch_idx = len(batch_rows) + 1
            transcript = batch_dir / f"transient-stage-{index}-batch-{batch_idx}.trn"
            start_mono = time.monotonic()
            with iteration_transcript(session, transcript):
                sol.run_calculation.transient_controls.time_step_size.set_state(dt)
                sol.run_calculation.dual_time_iterate(**dual_time_parameters(chunk, max_iter_per_step))
                if not session.application_runtime.is_solution_data_available():
                    raise ValueError("Solver produced no transient solution data")
            elapsed_s = time.monotonic() - start_mono

            parsed = parse_transient_trn(transcript, max_iter_per_step=max_iter_per_step)
            if parsed["fatal_signals"]:
                if "negative_cell_volume" in parsed["fatal_signals"]:
                    raise ValueError("negative_cell_volume")
                if "license_lost" in parsed["fatal_signals"]:
                    raise ValueError("license_lost")
                raise ValueError("divergence")
            if parsed["non_finite_row_count"] > 0:
                raise ValueError("nan_or_inf")
            if parsed["divergence_flags"]:
                raise ValueError("divergence")
            if parsed["time_step_count"] != chunk:
                raise ValueError("transient_step_count_mismatch")
            for step in parsed["steps"]:
                if step["flow_time_s"] is None:
                    raise ValueError("incomplete_transient_transcript")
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

            flow_time_s = _read_flow_time(session, {})
            expected_time = start_time + (completed_steps + chunk) * dt
            if not math.isclose(flow_time_s, expected_time, rel_tol=1e-9, abs_tol=dt * 1e-6):
                raise ValueError("transient_solver_time_mismatch")
            if parsed["last_coupled_residuals"] is not None:
                last_residuals = parsed["last_coupled_residuals"]
            if not parsed["all_steps_converged"]:
                all_steps_converged = False
            if parsed["pathology_warnings"]:
                pathology.append(parsed["pathology_warnings"])

            if phase_history:
                current_inventory, fluxes = phase_sample(session, settings, guard)
            else:
                if sample_fluxes is None:
                    sample_fluxes = reports.enter_context(surface_reports(session, settings))
                fluxes = sample_fluxes()
            meas_vals: dict[str, Any] = {}
            if settings.get("measurements"):
                meas_vals = evaluate_measurements(session, settings["measurements"])
            scalar_metrics = _extract_scalar_metrics(fluxes, meas_vals)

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
                "inventory": current_inventory if phase_history else _inventory(session, settings),
                "fluxes": fluxes,
                "inner_iterations": parsed["residual_row_count"],
                "repeated_initial_rows": parsed["repeated_initial_rows"],
                "step_count": chunk,
                "steps_parsed": parsed["time_step_count"],
                "total_steps_completed": completed_steps,
                "remaining_steps": remaining,
                "time_step_s": dt,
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
                options = energy_options(session.settings.setup.models, write=False)
                if options != methods["settings_audit"][-1]["observed_setup"]["energy_options"]:
                    raise ValueError("transient_energy_options_drift")
                record["energy_options"] = options
            with history_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, allow_nan=False) + "\n")
            batch_rows.append(record)

            if hasattr(guard, "publish") and callable(guard.publish):
                guard.publish(record)

            if remaining > 0 and not journal and batch_idx in checkpoint_batches:
                guard()
                reports.close()
                sample_fluxes = None
                backend.checkpoint(f"{tx_tag}-transient-s{index}-b{batch_idx}")

    verify_settings(session, settings, methods, f"stage_{index}_end", final=final)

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
    if phase_history:
        from omp_platform.post.vof_transient import replay_phase_history
        phase_spec = dict(settings["regional"], materials=settings["materials"], physics=settings["physics"],
                          measurements=settings["measurements"], solution=dict(stages=[params]))
        storage = replay_phase_history(phase_spec, initial_inventory["phase_volume_m3"], history_path, history_sha)
    for prior in stages:
        if prior.get("time_history_rel_path") == "solve/time_history.jsonl":
            prior["time_history_sha256"] = history_sha
    return {
        "mode": "transient",
        "transient_storage": storage,
        "time_step_s": dt,
        "steps_completed": completed_steps,
        "completed": actual_iterations,
        "flow_time_start_s": start_time,
        "initial_inventory": initial_inventory,
        "flow_time_end_s": batch_rows[-1]["flow_time_s"] if batch_rows else None,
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

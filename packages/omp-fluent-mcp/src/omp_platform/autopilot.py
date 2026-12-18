"""Autonomous Solver Autopilot — online residual, monitor, and resource watchdog.

Analyzes streaming solver telemetry to detect pre-divergence, limit-cycle
oscillation, residual stalls, false convergence (residual low while physical
monitor drifts), and memory pressure. Emits bounded checkpoint and
single-variable URF trial recommendations without overriding convergence gates.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from omp_platform.monitor_audit import relative_drift
from omp_platform.convergence_verdict import evaluate_saved_convergence


@dataclass(frozen=True)
class AutopilotConfig:
    window: int = 20
    target_residual: float = 1e-4
    divergence_log_slope: float = 0.03
    divergence_jump_decades: float = 1.0
    oscillation_flip_rate: float = 0.55
    oscillation_rel_amp: float = 0.10
    stall_log_slope: float = 0.002
    monitor_drift_rel: float = 0.01
    abort_commit_free_gb: float = 2.0


@dataclass
class AutopilotDecision:
    state: str  # healthy | converged_candidate | oscillating | stalled | monitor_drifting | pre_divergence | diverged | resource_pressure
    health_score: int  # 0..100
    recommended_action: str
    checkpoint_required: bool
    single_variable_trial: dict[str, Any] | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _log10_slope(values: list[float]) -> float:
    n = len(values)
    if n < 2:
        return 0.0
    ys = [math.log10(max(abs(v), 1e-30)) for v in values]
    xs = list(range(n))
    mx = (n - 1) / 2.0
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    if denom == 0.0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom


def _sign_flip_rate(values: list[float]) -> float:
    diffs = [b - a for a, b in zip(values, values[1:]) if abs(b - a) > 0.0]
    if len(diffs) < 2:
        return 0.0
    flips = sum(1 for a, b in zip(diffs, diffs[1:]) if a * b < 0.0)
    return flips / (len(diffs) - 1)


def _relative_amplitude(values: list[float]) -> float:
    if not values:
        return 0.0
    lo, hi = min(values), max(values)
    mean_abs = sum(abs(v) for v in values) / len(values)
    return (hi - lo) / max(mean_abs, 1e-30)


def evaluate_telemetry(
    residuals: dict[str, list[float]],
    *,
    monitors: dict[str, list[float]] | None = None,
    commit_free_gb: float | None = None,
    current_urf: dict[str, float] | None = None,
    config: AutopilotConfig = AutopilotConfig(),
) -> AutopilotDecision:
    """Evaluate solver telemetry and return a bounded operational decision."""
    if commit_free_gb is not None and commit_free_gb <= config.abort_commit_free_gb:
        return AutopilotDecision(
            state="resource_pressure",
            health_score=15,
            recommended_action="checkpoint_and_pause_resource",
            checkpoint_required=True,
            diagnostics={"commit_free_gb": commit_free_gb, "floor_gb": config.abort_commit_free_gb},
        )

    if not residuals:
        return AutopilotDecision(
            state="stalled",
            health_score=0,
            recommended_action="inspect_transcript_no_residuals",
            checkpoint_required=False,
            diagnostics={"reason": "empty residual history"},
        )

    per_eq: dict[str, dict[str, Any]] = {}
    diverged_eqs: list[str] = []
    pre_div_eqs: list[str] = []
    osc_eqs: list[str] = []
    stalled_eqs: list[str] = []
    unconverged_eqs: list[str] = []

    for eq, series in residuals.items():
        if not series:
            continue
        if any(not math.isfinite(v) or abs(v) > 1e8 for v in series):
            diverged_eqs.append(eq)
            per_eq[eq] = {"non_finite_or_exploded": True}
            continue
        win = series[-config.window :]
        slope = _log10_slope(win)
        flips = _sign_flip_rate(win)
        amp = _relative_amplitude(win)
        jump = math.log10(max(abs(win[-1]), 1e-30)) - math.log10(max(abs(win[0]), 1e-30))
        latest = abs(win[-1])
        per_eq[eq] = {
            "latest": latest,
            "log10_slope": round(slope, 5),
            "sign_flip_rate": round(flips, 3),
            "rel_amplitude": round(amp, 3),
            "window_jump_decades": round(jump, 3),
        }
        if latest > config.target_residual:
            unconverged_eqs.append(eq)
        if slope >= config.divergence_log_slope or jump >= config.divergence_jump_decades:
            pre_div_eqs.append(eq)
        elif flips >= config.oscillation_flip_rate and amp >= config.oscillation_rel_amp and latest > config.target_residual:
            osc_eqs.append(eq)
        elif len(win) >= max(8, config.window // 2) and abs(slope) <= config.stall_log_slope and latest > config.target_residual:
            stalled_eqs.append(eq)

    monitor_drifts: dict[str, float] = {}
    for name, series in (monitors or {}).items():
        win = [v for v in series[-config.window :] if math.isfinite(v)]
        if len(win) >= 4:
            drift = relative_drift(win)
            monitor_drifts[name] = round(drift, 5)

    drifting_monitors = [k for k, d in monitor_drifts.items() if d > config.monitor_drift_rel]
    diag = {"equations": per_eq, "monitor_drifts": monitor_drifts}

    if diverged_eqs:
        return AutopilotDecision(
            state="diverged",
            health_score=0,
            recommended_action="stop_and_rollback_to_checkpoint",
            checkpoint_required=False,
            diagnostics={**diag, "diverged_equations": diverged_eqs},
        )

    if pre_div_eqs:
        urf = current_urf or {}
        target_var = "pressure" if "continuity" in pre_div_eqs else pre_div_eqs[0]
        old_val = urf.get(target_var)
        new_val = round(max(0.1, old_val - 0.1), 3) if old_val is not None else None
        return AutopilotDecision(
            state="pre_divergence",
            health_score=20,
            recommended_action="save_pre_divergence_checkpoint_and_step_down_urf",
            checkpoint_required=True,
            single_variable_trial={
                "parameter": f"urf.{target_var}",
                "before": old_val,
                "proposed_after": new_val,
                "reason": f"rising residual slope in {pre_div_eqs}",
            },
            diagnostics={**diag, "pre_divergence_equations": pre_div_eqs},
        )

    if osc_eqs:
        urf = current_urf or {}
        target_var = "pressure" if "continuity" in osc_eqs else osc_eqs[0]
        old_val = urf.get(target_var)
        new_val = round(max(0.1, old_val - 0.05), 3) if old_val is not None else None
        return AutopilotDecision(
            state="oscillating",
            health_score=45,
            recommended_action="checkpoint_and_run_single_variable_urf_trial",
            checkpoint_required=True,
            single_variable_trial={
                "parameter": f"urf.{target_var}",
                "before": old_val,
                "proposed_after": new_val,
                "reason": f"limit-cycle oscillation in {osc_eqs}",
            },
            diagnostics={**diag, "oscillating_equations": osc_eqs},
        )

    if stalled_eqs:
        return AutopilotDecision(
            state="stalled",
            health_score=50,
            recommended_action="inspect_bc_mesh_or_gradient_limiter",
            checkpoint_required=True,
            diagnostics={**diag, "stalled_equations": stalled_eqs},
        )

    if not unconverged_eqs and drifting_monitors:
        return AutopilotDecision(
            state="monitor_drifting",
            health_score=65,
            recommended_action="continue_iterations_do_not_declare_converged",
            checkpoint_required=False,
            diagnostics={**diag, "drifting_monitors": drifting_monitors},
        )

    if not unconverged_eqs:
        return AutopilotDecision(
            state="converged_candidate",
            health_score=95,
            recommended_action="save_final_pair_and_run_conservation_gate",
            checkpoint_required=True,
            diagnostics=diag,
        )

    return AutopilotDecision(
        state="healthy",
        health_score=80,
        recommended_action="continue_bounded_segment",
        checkpoint_required=False,
        diagnostics=diag,
    )


def _series_from_saved_verdict(verdict: dict[str, Any]) -> dict[str, list[float]]:
    check = verdict["convergence_check"]
    columns = [str(column) for column in (check.get("columns") or [])]
    rows = [row for row in (verdict.get("residual_rows") or []) if isinstance(row, dict)]
    names = {column.lower(): column for column in columns}
    series: dict[str, list[float]] = {name: [] for name in names}
    for row in rows:
        for name, column in names.items():
            value = row.get(column)
            series[name].append(float("nan") if value is None else float(value))
    return {name: values for name, values in series.items() if values}


def parse_fluent_transcript_residuals(transcript_path: str | Path) -> dict[str, list[float]]:
    """Parse residual series through the canonical saved-convergence verdict."""
    verdict = evaluate_saved_convergence(transcript_path)
    return _series_from_saved_verdict(verdict)


def evaluate_transcript_and_plan(
    *,
    transcript_path: str | Path | None = None,
    residuals: dict[str, list[float]] | None = None,
    monitors: dict[str, list[float]] | None = None,
    current_urf: dict[str, float] | None = None,
    scheme_order: int = 2,
    segment_iters: int = 100,
    solver_type: str = "pressure-based",
    probe_host_commit: bool = True,
    config: AutopilotConfig = AutopilotConfig(),
) -> dict[str, Any]:
    """Closed-loop L3 solver guard: parse transcript + host commit + emit next action plan."""
    res_data = dict(residuals or {})
    saved_verdict: dict[str, Any] | None = None
    if transcript_path is not None and not res_data:
        saved_verdict = evaluate_saved_convergence(transcript_path)
        res_data = _series_from_saved_verdict(saved_verdict)

    commit_free_gb: float | None = None
    commit_probe_error: str | None = None
    if probe_host_commit:
        try:
            from omp_platform.preflight import probe_resources
            commit_free_gb = probe_resources().commit_available_gb
        except Exception as exc:
            commit_free_gb = None
            commit_probe_error = f"{type(exc).__name__}: {exc}"

    decision = evaluate_telemetry(
        res_data,
        monitors=monitors,
        commit_free_gb=commit_free_gb,
        current_urf=current_urf,
        config=config,
    )
    if (
        saved_verdict is not None
        and saved_verdict.get("convergence_check", {}).get("solve_outcome") == "diverged"
        and decision.state != "diverged"
    ):
        decision = AutopilotDecision(
            state="diverged",
            action="stop_and_rollback",
            rationale="Saved transcript convergence check reported solver divergence.",
            triggers=list(decision.triggers) + ["transcript_solve_outcome:diverged"],
            metrics=dict(decision.metrics),
        )

    next_pyfluent_plan: list[str] = []
    if decision.state == "converged_candidate":
        if scheme_order == 1:
            next_pyfluent_plan = [
                "# First-order warm-start converged: checkpoint then promote to second-order upwind",
                "session.settings.file.write_case_data(file_name='chk_first_order.cas.h5')",
                "session.settings.solution.methods.discretization_scheme['mom'] = 'second-order-upwind'",
                f"session.settings.solution.run_calculation.iterate(iter_count={segment_iters})",
            ]
        else:
            next_pyfluent_plan = [
                "session.settings.file.write_case_data(file_name='final_converged.cas.h5')",
                "# Run compute_boundary_flux / compute_flux_balance for L3 conservation gate",
            ]
    elif decision.state in {"pre_divergence", "oscillating"} and decision.single_variable_trial:
        trial = decision.single_variable_trial
        param = str(trial.get("parameter", "")).replace("urf.", "")
        after = trial.get("proposed_after")
        stype = str(solver_type or "pressure-based").strip().lower()
        if stype == "density-based":
            adjust_cmd = "session.settings.solution.controls.courant_number = 0.5 * session.settings.solution.controls.courant_number()"
        elif stype == "coupled-pseudo":
            adjust_cmd = f"session.settings.solution.controls.pseudo_time_explicit_relaxation_factor.global_dt_pseudo_relax['{param}'] = {after or 0.3}"
        else:
            adjust_cmd = (
                f"session.settings.solution.controls.under_relaxation['{param}'] = {after}"
                if after is not None
                else f"# Lower URF for {param}"
            )
        next_pyfluent_plan = [
            "session.settings.file.write_case_data(file_name='chk_before_urf_trial.cas.h5')",
            adjust_cmd,
            f"session.settings.solution.run_calculation.iterate(iter_count={max(25, segment_iters // 2)})",
        ]
    elif decision.state == "diverged":
        next_pyfluent_plan = [
            "# STOP: reload last valid checkpoint; do not continue diverged field",
            "session.settings.file.read_case_data(file_name='chk_last_good.cas.h5')",
        ]
    elif decision.state == "healthy":
        next_pyfluent_plan = [
            f"session.settings.solution.run_calculation.iterate(iter_count={segment_iters})"
        ]

    return {
        "decision": decision.to_dict(),
        "iterations_parsed": max((len(v) for v in res_data.values()), default=0),
        "commit_free_gb": commit_free_gb,
        "commit_probe_error": commit_probe_error,
        "scheme_order": scheme_order,
        "next_pyfluent_plan": next_pyfluent_plan,
        "convergence_check": (
            saved_verdict["convergence_check"] if saved_verdict is not None else None
        ),
    }

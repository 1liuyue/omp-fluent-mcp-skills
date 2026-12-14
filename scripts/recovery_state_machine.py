"""Controlled finite-step convergence recovery state machine.

Composes ``scripts/fluent_error_locator.py`` (M2 fault detection) with
``scripts/solver_event_logger.py`` (append-only ``events.jsonl``), enforcing
AGENTS.md hard boundaries:
- Never auto-tune on license errors, negative cell volume, or invalid wall y*.
- Never proceed without a saved checkpoint.
- Single-variable trial only, bounded attempts, stop if residual worsens.
- Discretization/URF adjustments never replace convergence criteria.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from fluent_error_locator import _load_diagnose_module, locate_errors  # noqa: E402
from solver_event_logger import SolverEventLogger  # noqa: E402

HEALTHY = "HEALTHY"
ROLLBACK_AND_TUNE = "ROLLBACK_AND_TUNE"
REVISE_SCHEME = "REVISE_SCHEME"
ESCALATE_HUMAN = "ESCALATE_HUMAN"
HALTED_BUDGET_EXHAUSTED = "HALTED_BUDGET_EXHAUSTED"
HALTED_RESIDUAL_WORSENED = "HALTED_RESIDUAL_WORSENED"


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _latest_continuity(transcript_path: Path, encoding: str = "gbk") -> tuple[float | None, bool]:
    diag_mod = _load_diagnose_module()
    text, _ = diag_mod.decode_transcript(transcript_path, preferred=encoding)
    _, rows = diag_mod.parse_residuals(text)
    if not rows:
        return None, False
    val = rows[-1].get("continuity")
    if val is None:
        return None, "continuity" in rows[-1]
    if isinstance(val, (int, float)) and math.isfinite(float(val)):
        return float(val), False
    return None, True


def _next_single_variable_trial(
    attempt_idx: int,
    *,
    current_urf_p: float,
    current_urf_m: float,
    current_dt_s: float | None,
) -> dict[str, Any]:
    if attempt_idx == 0 and current_urf_p > 0.15:
        next_urf = max(0.15, round(current_urf_p - 0.10, 2))
        return {
            "attempt": attempt_idx + 1,
            "action": "urf_step_down",
            "variable": "solver.urf.pressure",
            "equation": "pressure",
            "before": current_urf_p,
            "after": next_urf,
            "units": "dimensionless",
            "convergence_claim_allowed": False,
            "reason": "Single-variable pressure URF step-down from checkpoint",
        }
    if attempt_idx <= 1 and current_dt_s is not None and current_dt_s > 0:
        next_dt = current_dt_s / 2.0
        return {
            "attempt": attempt_idx + 1,
            "action": "dt_halve",
            "variable": "solver.transient.dt",
            "before": current_dt_s,
            "after": next_dt,
            "units": "s",
            "convergence_claim_allowed": False,
            "reason": "Single-variable transient time-step halving from checkpoint",
        }
    if attempt_idx <= 1 and current_urf_m > 0.30:
        next_m = max(0.30, round(current_urf_m - 0.20, 2))
        return {
            "attempt": attempt_idx + 1,
            "action": "urf_step_down",
            "variable": "solver.urf.momentum",
            "equation": "momentum",
            "before": current_urf_m,
            "after": next_m,
            "units": "dimensionless",
            "convergence_claim_allowed": False,
            "reason": "Single-variable momentum URF step-down from checkpoint",
        }
    return {
        "attempt": attempt_idx + 1,
        "action": "discretization_trial",
        "variable": "solver.discretization.momentum",
        "before": "second-order-upwind",
        "after": "first-order-upwind",
        "units": "scheme",
        "convergence_claim_allowed": False,
        "reason": "Bounded first-order stabilization trial only; must restore second-order and never claim convergence",
    }


def _recovery_plan_path(run_root: Path) -> Path:
    evidence = run_root / ".evidence"
    if not evidence.is_dir():
        return run_root / "derived" / "recovery_plan.json"
    version = "v1"
    current_path = evidence / "current.json"
    if current_path.is_file():
        try:
            current = json.loads(current_path.read_text(encoding="utf-8"))
            if isinstance(current, dict) and isinstance(current.get("result_version"), str):
                version = current["result_version"]
        except (OSError, json.JSONDecodeError):
            pass
    return evidence / version / "evidence" / "recovery_plan.json"

def _load_prior_plan(plan_path: Path) -> dict[str, Any]:
    if not plan_path.is_file():
        return {"attempts_used": 0, "history": [], "checkpoint_continuity": None}
    try:
        data = json.loads(plan_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"attempts_used": 0, "history": [], "checkpoint_continuity": None}


def _record_events(
    logger: SolverEventLogger,
    *,
    checkpoint: str,
    current_iter: int | None,
    trial: dict[str, Any],
    readback: Any,
) -> None:
    logger.checkpoint_rollback(
        from_iter=current_iter if current_iter is not None else 0,
        to_checkpoint=checkpoint,
        reason=trial["reason"],
    )
    act = trial["action"]
    if act == "urf_step_down":
        logger.urf_step_down(
            equation=str(trial.get("equation") or "pressure"),
            before=float(trial["before"]),
            after=float(trial["after"]),
            checkpoint=checkpoint,
            reason=trial["reason"],
            readback=readback,
        )
    elif act == "dt_halve":
        logger.dt_halve(
            before_s=float(trial["before"]),
            after_s=float(trial["after"]),
            checkpoint=checkpoint,
            reason=trial["reason"],
            readback=readback,
        )
    else:
        logger.emit(
            phase="recovery",
            action=act,
            target=str(trial["variable"]),
            before=trial["before"],
            after=trial["after"],
            units=str(trial.get("units") or ""),
            mutating=True,
            readback=readback,
            checkpoint=checkpoint,
            reason=trial["reason"],
            iteration=current_iter,
        )


def evaluate_recovery_step(
    run_dir: Path,
    transcript_path: Path,
    *,
    last_checkpoint: str | None,
    current_iter: int | None = None,
    current_urf_p: float = 0.30,
    current_urf_m: float = 0.70,
    current_dt_s: float | None = None,
    checkpoint_continuity: float | None = None,
    continuity_target: float = 1e-4,
    max_attempts: int = 3,
    wall_json: Path | None = None,
    dry_run: bool = True,
    write_plan: bool = True,
    apply_callback: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    encoding: str = "gbk",
) -> dict[str, Any]:
    """Evaluate one bounded recovery decision step and optionally commit recovery telemetry."""
    run_root = Path(run_dir).resolve()
    plan_path = _recovery_plan_path(run_root)
    prior = _load_prior_plan(plan_path)
    attempts_used = int(prior.get("attempts_used") or 0)
    history = list(prior.get("history") or [])
    baseline_cont = (
        checkpoint_continuity
        if checkpoint_continuity is not None
        else prior.get("checkpoint_continuity")
    )

    diagnosis = locate_errors(
        Path(transcript_path).resolve(),
        wall_json=wall_json,
        continuity_target=continuity_target,
        current_urf_p=current_urf_p,
        current_dt_s=current_dt_s,
        encoding=encoding,
    )
    latest_cont, non_finite_cont = _latest_continuity(Path(transcript_path).resolve(), encoding=encoding)
    verdict = diagnosis.get("verdict")
    allow_tuning = bool(diagnosis.get("allow_numeric_tuning"))
    blockers = [f for f in diagnosis.get("findings", []) if f.get("severity") == "blocker"]

    state: str
    reason: str
    rollback_to: str | None = None
    trial: dict[str, Any] | None = None
    readback: Any = None

    if verdict == "escalate" or not allow_tuning:
        state = ESCALATE_HUMAN
        reason = "hard_boundary_escalation"
    elif verdict == "proceed" and not blockers and not non_finite_cont:
        state = HEALTHY
        reason = "no_divergence_or_oscillation"
    elif verdict == "revise" and not non_finite_cont:
        state = REVISE_SCHEME
        reason = "stalled_convergence_needs_scheme_or_monitor_review"
    else:
        if not last_checkpoint:
            state = ESCALATE_HUMAN
            reason = "no_stable_checkpoint"
        elif (
            attempts_used >= 1
            and (
                non_finite_cont
                or (
                    baseline_cont is not None
                    and latest_cont is not None
                    and latest_cont > float(baseline_cont) * 1.5
                )
            )
        ):
            state = HALTED_RESIDUAL_WORSENED
            rollback_to = last_checkpoint
            reason = "residual_worsened_after_trial_stop_at_checkpoint"
        elif attempts_used >= max_attempts:
            state = HALTED_BUDGET_EXHAUSTED
            rollback_to = last_checkpoint
            reason = f"recovery_attempt_budget_exhausted ({attempts_used}/{max_attempts})"
        else:
            state = ROLLBACK_AND_TUNE
            rollback_to = last_checkpoint
            reason = "bounded_single_variable_trial"
            trial = _next_single_variable_trial(
                attempts_used,
                current_urf_p=current_urf_p,
                current_urf_m=current_urf_m,
                current_dt_s=current_dt_s,
            )
            if not dry_run:
                if callable(apply_callback):
                    cb_res = apply_callback(dict(trial))
                    if isinstance(cb_res, dict):
                        readback = cb_res.get("readback", cb_res)
                    else:
                        readback = cb_res
                logger = SolverEventLogger(run_root)
                _record_events(
                    logger,
                    checkpoint=last_checkpoint,
                    current_iter=current_iter,
                    trial=trial,
                    readback=readback,
                )
                attempts_used += 1
                if baseline_cont is None and latest_cont is not None:
                    baseline_cont = latest_cont

    step_record = {
        "utc": _utc_now(),
        "state": state,
        "reason": reason,
        "rollback_to": rollback_to,
        "trial": trial,
        "readback": readback,
        "latest_continuity": latest_cont,
        "dry_run": bool(dry_run),
    }
    history.append(step_record)
    result = {
        "schema_version": 1,
        "tool": "recovery_state_machine.py",
        "updated_utc": step_record["utc"],
        "state": state,
        "reason": reason,
        "rollback_to": rollback_to,
        "trial": trial,
        "attempts_used": attempts_used,
        "max_attempts": max_attempts,
        "checkpoint_continuity": baseline_cont,
        "latest_continuity": latest_cont,
        "human_review_required": state in {
            ESCALATE_HUMAN,
            REVISE_SCHEME,
            HALTED_BUDGET_EXHAUSTED,
            HALTED_RESIDUAL_WORSENED,
        },
        "diagnosis": diagnosis,
        "history": history,
    }
    if write_plan:
        plan_path.parent.mkdir(parents=True, exist_ok=True)
        plan_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate one bounded convergence recovery step.")
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("transcript", type=Path)
    parser.add_argument("--checkpoint", default=None, help="Last verified stable checkpoint name")
    parser.add_argument("--iter", type=int, default=None, dest="current_iter")
    parser.add_argument("--urf-p", type=float, default=0.30)
    parser.add_argument("--urf-m", type=float, default=0.70)
    parser.add_argument("--dt", type=float, default=None)
    parser.add_argument("--checkpoint-continuity", type=float, default=None)
    parser.add_argument("--continuity-target", type=float, default=1e-4)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--wall-json", type=Path, default=None)
    parser.add_argument("--commit", action="store_true", help="Log rollback and trial events to events.jsonl")
    args = parser.parse_args(argv)

    res = evaluate_recovery_step(
        args.run_dir,
        args.transcript,
        last_checkpoint=args.checkpoint,
        current_iter=args.current_iter,
        current_urf_p=args.urf_p,
        current_urf_m=args.urf_m,
        current_dt_s=args.dt,
        checkpoint_continuity=args.checkpoint_continuity,
        continuity_target=args.continuity_target,
        max_attempts=args.max_attempts,
        wall_json=args.wall_json,
        dry_run=not args.commit,
    )
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

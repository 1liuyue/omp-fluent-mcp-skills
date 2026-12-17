"""Event-driven in-loop Smart Solve Guard (SolverEvent.ITERATION_ENDED + interrupt()).

Evaluates streaming iteration telemetry inside a lightweight callback and
immediately interrupts the solver on NaN/Inf, sharp residual blow-up (>10x),
or verified target-residual early convergence, eliminating wasted iterations.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class SmartSolveGuardConfig:
    check_every: int = 5
    max_residual_jump_factor: float = 10.0
    target_continuity: float | None = None
    min_iters_before_early_stop: int = 20


@dataclass
class SmartSolveGuardState:
    triggered: bool = False
    trigger_reason: str | None = None
    trigger_iteration: int | None = None
    last_seen_iteration: int = -1
    history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_live_step(
    iteration: int,
    residuals: dict[str, float],
    *,
    state: SmartSolveGuardState,
    config: SmartSolveGuardConfig = SmartSolveGuardConfig(),
) -> str | None:
    """Evaluate one deduplicated iteration step; return interrupt reason or None."""
    if iteration <= state.last_seen_iteration:
        return None
    state.last_seen_iteration = iteration

    for eq, val in residuals.items():
        if not math.isfinite(float(val)):
            state.triggered = True
            state.trigger_reason = f"non_finite_residual:{eq}"
            state.trigger_iteration = iteration
            return state.trigger_reason

    prev = state.history[-1]["residuals"] if state.history else None
    state.history.append({"iteration": iteration, "residuals": dict(residuals)})

    if prev is not None:
        for eq, val in residuals.items():
            p = prev.get(eq)
            if p is not None and p > 1e-12 and float(val) > p * config.max_residual_jump_factor:
                state.triggered = True
                state.trigger_reason = f"residual_jump:{eq}:{p:.3e}->{val:.3e}"
                state.trigger_iteration = iteration
                return state.trigger_reason

    if (
        config.target_continuity is not None
        and iteration >= config.min_iters_before_early_stop
        and "continuity" in residuals
        and float(residuals["continuity"]) <= config.target_continuity
    ):
        state.triggered = True
        state.trigger_reason = f"target_continuity_reached:{residuals['continuity']:.3e}"
        state.trigger_iteration = iteration
        return state.trigger_reason

    return None


def attach_smart_solve_guard(
    solver: Any,
    *,
    config: SmartSolveGuardConfig = SmartSolveGuardConfig(),
) -> tuple[SmartSolveGuardState, str | None]:
    """Attach an event-driven ITERATION_ENDED guard to a live PyFluent solver."""
    state = SmartSolveGuardState()
    events = getattr(solver, "events", None)
    if events is None:
        return state, None
    try:
        from ansys.fluent.core import SolverEvent
    except Exception:  # noqa: BLE001
        return state, None

    cb_id_holder: list[str | None] = [None]

    def _on_iter(session: Any, event_info: Any) -> None:
        it = int(getattr(event_info, "index", state.last_seen_iteration + 1))
        if config.check_every > 1 and (it % config.check_every != 0):
            return
        res_map: dict[str, float] = {}
        try:
            mon = getattr(session, "monitors", None)
            if mon is not None:
                data = mon.get_monitor_set_data(monitor_set_name="residual")
                if isinstance(data, tuple) and len(data) == 2 and isinstance(data[1], dict):
                    for k, arr in data[1].items():
                        if len(arr) > 0:
                            res_map[str(k)] = float(arr[-1])
        except Exception:  # noqa: BLE001
            return
        reason = evaluate_live_step(it, res_map, state=state, config=config)
        if reason is not None:
            try:
                session.settings.solution.run_calculation.interrupt()
            finally:
                if cb_id_holder[0] is not None:
                    try:
                        events.unregister_callback(cb_id_holder[0])
                    except Exception:  # noqa: BLE001
                        pass

    cb_id = events.register_callback(SolverEvent.ITERATION_ENDED, _on_iter)
    cb_id_holder[0] = cb_id
    return state, cb_id

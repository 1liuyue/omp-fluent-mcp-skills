"""Transient CFD CFL budget checks and burn-in-aware statistical stationarity window."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict


def check_cfl_budget(
    *,
    dt_s: float,
    velocity_m_s: float,
    min_cell_size_m: float,
    max_cfl: float = 1.0,
) -> dict[str, Any]:
    """Verify time-step Courant-Friedrichs-Lewy (CFL) number against a declared ceiling."""
    for name, val in (
        ("dt_s", dt_s),
        ("velocity_m_s", velocity_m_s),
        ("min_cell_size_m", min_cell_size_m),
        ("max_cfl", max_cfl),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"{name} must be a finite number")
    if float(dt_s) <= 0 or float(min_cell_size_m) <= 0 or float(max_cfl) <= 0 or float(velocity_m_s) < 0:
        raise ValueError("dt_s, min_cell_size_m, max_cfl must be > 0 and velocity_m_s >= 0")
    cfl = float(velocity_m_s) * float(dt_s) / float(min_cell_size_m)
    ok = cfl <= float(max_cfl)
    return {
        "cfl": cfl,
        "max_cfl": float(max_cfl),
        "recommended_max_dt_s": (float(max_cfl) * float(min_cell_size_m) / float(velocity_m_s))
        if float(velocity_m_s) > 0
        else None,
        "verdict": MECHANICAL_MAX_VERDICT.value if ok else Verdict.FAIL.value,
        "reason": "cfl_within_budget" if ok else "cfl_budget_exceeded",
    }


@dataclass
class TransientSample:
    time_s: float
    inner_converged: bool
    metrics: dict[str, float]


class TransientStatsWindow:
    """Evaluates statistical stationarity over physical time after discarding initial burn-in.

    Splits post-burn-in history into two equal physical-time halves and verifies that:
    1. All time steps inside the post-burn-in window achieved inner-iteration convergence;
    2. Post-burn-in physical time span meets `min_window_s` and sample count meets `min_samples`;
    3. Time-weighted mean drift between halves is within `mean_rel_tol` / `mean_abs_tol`.
    """

    def __init__(
        self,
        *,
        burn_in_time_s: float,
        min_window_s: float,
        min_samples: int = 8,
        mean_rel_tol: float = 0.01,
        mean_abs_tol: float = 1e-6,
    ) -> None:
        for name, val in (
            ("burn_in_time_s", burn_in_time_s),
            ("min_window_s", min_window_s),
            ("mean_rel_tol", mean_rel_tol),
            ("mean_abs_tol", mean_abs_tol),
        ):
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
                raise ValueError(f"{name} must be finite")
        if burn_in_time_s < 0 or min_window_s <= 0 or mean_rel_tol < 0 or mean_abs_tol < 0:
            raise ValueError("Invalid transient window tolerances")
        if isinstance(min_samples, bool) or not isinstance(min_samples, int) or min_samples < 4:
            raise ValueError("min_samples must be an integer >= 4")
        self.burn_in_time_s = float(burn_in_time_s)
        self.min_window_s = float(min_window_s)
        self.min_samples = min_samples
        self.mean_rel_tol = float(mean_rel_tol)
        self.mean_abs_tol = float(mean_abs_tol)
        self._samples: list[TransientSample] = []

    def observe(self, *, time_s: float, inner_converged: bool, metrics: dict[str, float]) -> None:
        if isinstance(time_s, bool) or not isinstance(time_s, (int, float)) or not math.isfinite(float(time_s)):
            raise ValueError("time_s must be finite")
        t = float(time_s)
        if self._samples and t <= self._samples[-1].time_s:
            raise ValueError("Transient sample time_s must be strictly increasing")
        if not isinstance(inner_converged, bool):
            raise ValueError("inner_converged must be a bool")
        clean: dict[str, float] = {}
        for k, v in metrics.items():
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                raise ValueError(f"Non-finite transient metric: {k}")
            clean[str(k)] = float(v)
        self._samples.append(TransientSample(time_s=t, inner_converged=inner_converged, metrics=clean))

    @staticmethod
    def _time_mean(samples: list[TransientSample], key: str) -> float:
        if len(samples) == 1:
            return samples[0].metrics[key]
        total_t = samples[-1].time_s - samples[0].time_s
        if total_t <= 0:
            raise ValueError("Non-positive time window")
        area = 0.0
        for s0, s1 in zip(samples, samples[1:]):
            dt = s1.time_s - s0.time_s
            area += 0.5 * (s0.metrics[key] + s1.metrics[key]) * dt
        return area / total_t

    def evaluate(self) -> dict[str, Any]:
        active = [s for s in self._samples if s.time_s >= self.burn_in_time_s]
        if len(active) < self.min_samples:
            return {
                "verdict": Verdict.UNKNOWN.value,
                "reason": "insufficient_post_burn_in_samples",
                "active_samples": len(active),
                "required_samples": self.min_samples,
            }
        span = active[-1].time_s - active[0].time_s
        if span < self.min_window_s:
            return {
                "verdict": Verdict.UNKNOWN.value,
                "reason": "insufficient_post_burn_in_time_span",
                "window_span_s": span,
                "required_window_s": self.min_window_s,
            }
        unconverged = [s.time_s for s in active if not s.inner_converged]
        if unconverged:
            return {
                "verdict": Verdict.FAIL.value,
                "reason": "unconverged_inner_time_steps",
                "unconverged_count": len(unconverged),
                "first_unconverged_time_s": unconverged[0],
            }

        mid = len(active) // 2
        first_half = active[: mid + 1]
        second_half = active[mid:]
        keys = sorted({k for s in active for k in s.metrics.keys()})
        if not keys:
            return {
                "verdict": Verdict.UNKNOWN.value,
                "reason": "no_metrics_observed",
                "window_span_s": span,
                "active_samples": len(active),
            }
        checks: dict[str, dict[str, Any]] = {}
        all_ok = True
        for key in keys:
            if any(key not in s.metrics for s in active):
                checks[key] = {"ok": False, "reason": "missing_metric_in_window"}
                all_ok = False
                continue
            m1 = self._time_mean(first_half, key)
            m2 = self._time_mean(second_half, key)
            drift = abs(m2 - m1)
            tol = max(self.mean_abs_tol, self.mean_rel_tol * max(abs(m1), abs(m2)))
            ok = drift <= tol
            if not ok:
                all_ok = False
            checks[key] = {
                "first_half_mean": m1,
                "second_half_mean": m2,
                "abs_drift": drift,
                "tolerance": tol,
                "ok": ok,
            }
        return {
            "verdict": MECHANICAL_MAX_VERDICT.value if all_ok else Verdict.UNKNOWN.value,
            "reason": "statistically_stationary" if all_ok else "transient_drift_exceeds_tolerance",
            "window_span_s": span,
            "active_samples": len(active),
            "metrics": checks,
        }

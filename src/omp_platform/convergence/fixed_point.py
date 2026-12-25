"""Universal solver-agnostic outer fixed-point coupler (pump PQ, network resistance, weak FSI/CHT)."""
from __future__ import annotations

import math
from typing import Any, Callable


class FixedPointCoupler:
    """Bounded outer fixed-point solver with constant or Aitken dynamic under-relaxation.

    Solves x = F(x) where `evaluate(x)` runs an inner CFD step (or returns target value(s))
    and returns the coupled target `g(x)`. Strictly fail-closed on non-finite values or bounds violations.
    """

    def __init__(
        self,
        *,
        rel_tol: float = 1e-3,
        abs_tol: float = 1e-6,
        max_iterations: int = 20,
        relaxation: float = 0.5,
        aitken: bool = False,
        bounds: tuple[float | None, float | None] = (None, None),
    ) -> None:
        if rel_tol < 0 or abs_tol < 0 or (rel_tol == 0 and abs_tol == 0):
            raise ValueError("Specify positive rel_tol or abs_tol")
        if max_iterations < 1:
            raise ValueError("max_iterations must be >= 1")
        if not (0.0 < relaxation <= 1.0):
            raise ValueError("relaxation must be in (0, 1]")
        lo, hi = bounds
        if lo is not None and hi is not None and lo >= hi:
            raise ValueError("Invalid bounds: lower must be < upper")
        self.rel_tol = float(rel_tol)
        self.abs_tol = float(abs_tol)
        self.max_iterations = int(max_iterations)
        self.relaxation = float(relaxation)
        self.aitken = bool(aitken)
        self.bounds = (lo, hi)

    def _check_finite_and_bounds(self, val: float, label: str) -> float:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"nonfinite_fixed_point_value:{label}")
        fval = float(val)
        lo, hi = self.bounds
        if (lo is not None and fval < lo) or (hi is not None and fval > hi):
            raise ValueError(f"fixed_point_out_of_bounds:{label}={fval}")
        return fval

    def solve(self, initial: float, evaluate: Callable[[float], float]) -> dict[str, Any]:
        """Iterate x_{k+1} = (1 - omega) * x_k + omega * evaluate(x_k) until converged or budget exhausted."""
        x = self._check_finite_and_bounds(initial, "initial")
        history: list[dict[str, float]] = []
        omega = self.relaxation
        prev_r: float | None = None

        for step in range(1, self.max_iterations + 1):
            target = self._check_finite_and_bounds(evaluate(x), f"target[{step}]")
            residual = target - x
            abs_err = abs(residual)
            denom = max(abs(target), abs(x), 1e-30)
            rel_err = abs_err / denom
            history.append({
                "iteration": step,
                "x": x,
                "target": target,
                "residual": residual,
                "abs_error": abs_err,
                "rel_error": rel_err,
                "omega": omega,
            })
            if abs_err <= self.abs_tol or rel_err <= self.rel_tol:
                return {
                    "converged": True,
                    "iterations": step,
                    "final_value": target,
                    "abs_error": abs_err,
                    "rel_error": rel_err,
                    "history": history,
                }
            if self.aitken and prev_r is not None:
                delta_r = residual - prev_r
                if abs(delta_r) > 1e-30:
                    omega_new = -omega * (prev_r / delta_r)
                    omega = min(1.0, max(0.05, omega_new))
            prev_r = residual
            x_next = x + omega * residual
            x = self._check_finite_and_bounds(x_next, f"iterate[{step}]")

        last = history[-1]
        return {
            "converged": False,
            "reason": "max_iterations_exceeded",
            "iterations": self.max_iterations,
            "final_value": x,
            "abs_error": last["abs_error"],
            "rel_error": last["rel_error"],
            "history": history,
        }

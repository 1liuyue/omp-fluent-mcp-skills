"""Bounded, single-variable CFD recovery state machine with hard-boundary halts."""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from omp_platform.verdicts import MECHANICAL_MAX_VERDICT, Verdict

HARD_BOUNDARY_REASONS: frozenset[str] = frozenset(
    {
        "negative_cell_volume",
        "nan_or_inf",
        "license_lost",
        "mesh_topology_corrupt",
        "physics_assumption_change",
    }
)

FORBIDDEN_RECOVERY_ACTIONS: frozenset[str] = frozenset(
    {
        "relax_acceptance_criteria",
        "disable_conservation_check",
        "ignore_divergence",
    }
)


def _parse_int_field(val: Any, field_name: str, *, minimum: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{field_name} must be an integer >= {minimum}, got {val!r}")
    if val < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}, got {val!r}")
    return val


def _parse_finite_float_field(val: Any, field_name: str, *, minimum: float, exclusive: bool = False) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{field_name} must be a finite number, got {val!r}")
    fval = float(val)
    if not math.isfinite(fval):
        raise ValueError(f"{field_name} must be finite, got {val!r}")
    if exclusive:
        if fval <= minimum:
            raise ValueError(f"{field_name} must be > {minimum}, got {val!r}")
    elif fval < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}, got {val!r}")
    return fval


@dataclass(frozen=True)
class RecoveryConfig:
    """Budget and safety limits for bounded automatic solver recovery."""

    max_attempts: int = 3
    max_consecutive_worsening: int = 1
    worsening_factor: float = 1.05

    def __post_init__(self) -> None:
        _parse_int_field(self.max_attempts, "max_attempts", minimum=1)
        _parse_int_field(self.max_consecutive_worsening, "max_consecutive_worsening", minimum=1)
        _parse_finite_float_field(self.worsening_factor, "worsening_factor", minimum=1.0, exclusive=True)


@dataclass(frozen=True)
class RecoveryDecision:
    """Structured decision emitted by RecoveryStateMachine."""

    action: str
    verdict: str
    reason: str
    attempt_number: int
    details: dict[str, Any] = field(default_factory=dict)


class RecoveryStateMachine:
    """Enforces bounded, single-variable recovery with immediate halts on hard boundaries."""

    def __init__(self, config: RecoveryConfig | None = None) -> None:
        self.config = config or RecoveryConfig()
        self.attempts: int = 0
        self.consecutive_worsening: int = 0
        self.best_residual: float | None = None
        self.best_residuals: dict[str, float] = {}
        self.best_checkpoint_ref: str | None = None
        self.halted: bool = False
        self.halt_reason: str | None = None
        self.history: list[RecoveryDecision] = []

    def to_dict(self) -> dict[str, Any]:
        """Serialize full state-machine state for durable SQLite persistence."""
        return {
            "config": {
                "max_attempts": self.config.max_attempts,
                "max_consecutive_worsening": self.config.max_consecutive_worsening,
                "worsening_factor": self.config.worsening_factor,
            },
            "attempts": self.attempts,
            "consecutive_worsening": self.consecutive_worsening,
            "best_residual": self.best_residual,
            "best_residuals": dict(self.best_residuals),
            "best_checkpoint_ref": self.best_checkpoint_ref,
            "halted": self.halted,
            "halt_reason": self.halt_reason,
            "history": [
                {
                    "action": d.action,
                    "verdict": d.verdict,
                    "reason": d.reason,
                    "attempt_number": d.attempt_number,
                    "details": dict(d.details),
                }
                for d in self.history
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "RecoveryStateMachine":
        """Rehydrate a RecoveryStateMachine from a persisted dictionary with fail-closed validation."""
        if data is None or data == {}:
            return cls()
        if not isinstance(data, dict):
            raise ValueError(f"Recovery state payload must be a dict, got {type(data).__name__}")
        cfg_raw = data.get("config")
        if cfg_raw is None:
            cfg_raw = {}
        elif not isinstance(cfg_raw, dict):
            raise ValueError(f"Recovery state config must be a dict, got {type(cfg_raw).__name__}")
        cfg = RecoveryConfig(
            max_attempts=_parse_int_field(cfg_raw.get("max_attempts", 3), "max_attempts", minimum=1),
            max_consecutive_worsening=_parse_int_field(
                cfg_raw.get("max_consecutive_worsening", 1), "max_consecutive_worsening", minimum=1
            ),
            worsening_factor=_parse_finite_float_field(
                cfg_raw.get("worsening_factor", 1.05), "worsening_factor", minimum=1.0, exclusive=True
            ),
        )
        sm = cls(config=cfg)
        sm.attempts = _parse_int_field(data.get("attempts", 0), "attempts", minimum=0)
        sm.consecutive_worsening = _parse_int_field(
            data.get("consecutive_worsening", 0), "consecutive_worsening", minimum=0
        )
        best = data.get("best_residual")
        sm.best_residual = (
            _parse_finite_float_field(best, "best_residual", minimum=0.0) if best is not None else None
        )
        best_vec = data.get("best_residuals")
        if best_vec is not None:
            if not isinstance(best_vec, dict):
                raise ValueError(f"best_residuals must be a dict, got {type(best_vec).__name__}")
            sm.best_residuals = {
                str(k): _parse_finite_float_field(v, f"best_residuals.{k}", minimum=0.0)
                for k, v in best_vec.items()
            }
        ckpt_ref = data.get("best_checkpoint_ref")
        if ckpt_ref is not None and not isinstance(ckpt_ref, str):
            raise ValueError(f"best_checkpoint_ref must be a string or None, got {type(ckpt_ref).__name__}")
        sm.best_checkpoint_ref = ckpt_ref.strip() if isinstance(ckpt_ref, str) and ckpt_ref.strip() else None
        halted_raw = data.get("halted", False)
        if not isinstance(halted_raw, bool):
            raise ValueError(f"halted must be a bool, got {halted_raw!r}")
        sm.halted = halted_raw
        sm.halt_reason = str(data["halt_reason"]) if data.get("halt_reason") is not None else None
        sm.history = [
            RecoveryDecision(
                action=str(item["action"]),
                verdict=str(item.get("verdict", "")),
                reason=str(item.get("reason", "")),
                attempt_number=_parse_int_field(item.get("attempt_number", 0), "attempt_number", minimum=0),
                details=dict(item.get("details") or {}),
            )
            for item in (data.get("history") or [])
            if isinstance(item, dict) and "action" in item
        ]
        return sm

    def evaluate(
        self,
        *,
        symptom: str,
        current_residual: float | None,
        equation_residuals: dict[str, float] | None = None,
        checkpoint_ref: str | None = None,
        proposed_changes: dict[str, Any] | None = None,
        proposed_action: str | None = None,
        has_valid_checkpoint: bool = True,
    ) -> RecoveryDecision:
        """Evaluate whether one more bounded recovery attempt is permitted."""
        if self.halted:
            decision = RecoveryDecision(
                action="halt",
                verdict=Verdict.BLOCKED.value,
                reason=f"already_halted:{self.halt_reason}",
                attempt_number=self.attempts,
            )
            self.history.append(decision)
            return decision

        # 1. Hard-boundary immediate halt
        if symptom in HARD_BOUNDARY_REASONS:
            self.halted = True
            self.halt_reason = f"hard_boundary:{symptom}"
            decision = RecoveryDecision(
                action="halt_hard_boundary",
                verdict=Verdict.BLOCKED.value,
                reason=self.halt_reason,
                attempt_number=self.attempts,
                details={"symptom": symptom},
            )
            self.history.append(decision)
            return decision

        # 2. Non-finite or negative residual is also a hard boundary
        if current_residual is not None:
            if (
                isinstance(current_residual, bool)
                or not isinstance(current_residual, (int, float))
                or not math.isfinite(float(current_residual))
            ):
                self.halted = True
                self.halt_reason = "hard_boundary:nan_or_inf"
                decision = RecoveryDecision(
                    action="halt_hard_boundary",
                    verdict=Verdict.BLOCKED.value,
                    reason=self.halt_reason,
                    attempt_number=self.attempts,
                )
                self.history.append(decision)
                return decision
            if float(current_residual) < 0.0:
                self.halted = True
                self.halt_reason = "hard_boundary:negative_residual"
                decision = RecoveryDecision(
                    action="halt_hard_boundary",
                    verdict=Verdict.BLOCKED.value,
                    reason=self.halt_reason,
                    attempt_number=self.attempts,
                )
                self.history.append(decision)
                return decision

        # 2b. Validate per-equation residual vector when supplied
        parsed_eq: dict[str, float] | None = None
        if equation_residuals is not None:
            if not isinstance(equation_residuals, dict) or not equation_residuals:
                raise ValueError("equation_residuals must be a non-empty dict when provided")
            parsed_eq = {}
            for eq_name, eq_val in equation_residuals.items():
                if (
                    isinstance(eq_val, bool)
                    or not isinstance(eq_val, (int, float))
                    or not math.isfinite(float(eq_val))
                ):
                    self.halted = True
                    self.halt_reason = "hard_boundary:nan_or_inf"
                    decision = RecoveryDecision(
                        action="halt_hard_boundary",
                        verdict=Verdict.BLOCKED.value,
                        reason=self.halt_reason,
                        attempt_number=self.attempts,
                        details={"equation": str(eq_name)},
                    )
                    self.history.append(decision)
                    return decision
                if float(eq_val) < 0.0:
                    self.halted = True
                    self.halt_reason = "hard_boundary:negative_residual"
                    decision = RecoveryDecision(
                        action="halt_hard_boundary",
                        verdict=Verdict.BLOCKED.value,
                        reason=self.halt_reason,
                        attempt_number=self.attempts,
                        details={"equation": str(eq_name)},
                    )
                    self.history.append(decision)
                    return decision
                parsed_eq[str(eq_name)] = float(eq_val)

        # 3. Forbid weakening acceptance criteria
        if proposed_action in FORBIDDEN_RECOVERY_ACTIONS:
            self.halted = True
            self.halt_reason = f"forbidden_action:{proposed_action}"
            decision = RecoveryDecision(
                action="reject_forbidden_action",
                verdict=Verdict.BLOCKED.value,
                reason=self.halt_reason,
                attempt_number=self.attempts,
            )
            self.history.append(decision)
            return decision

        # 4. Require a valid checkpoint before attempting recovery mutation
        if not has_valid_checkpoint:
            self.halted = True
            self.halt_reason = "missing_valid_checkpoint"
            decision = RecoveryDecision(
                action="halt_no_checkpoint",
                verdict=Verdict.BLOCKED.value,
                reason=self.halt_reason,
                attempt_number=self.attempts,
            )
            self.history.append(decision)
            return decision

        # 5. Enforce single-variable change rule
        changes = proposed_changes or {}
        if len(changes) != 1:
            decision = RecoveryDecision(
                action="reject_multi_variable_change",
                verdict=Verdict.BLOCKED.value,
                reason="recovery_must_modify_exactly_one_parameter",
                attempt_number=self.attempts,
                details={"changed_keys": sorted(changes.keys())},
            )
            self.history.append(decision)
            return decision

        # 6. Check residual worsening (scalar and/or per-equation vector)
        worsened = False
        worsen_details: dict[str, Any] = {}
        if current_residual is not None:
            res_val = float(current_residual)
            if self.best_residual is not None and res_val > self.best_residual * self.config.worsening_factor:
                worsened = True
                worsen_details["best_residual"] = self.best_residual
                worsen_details["current_residual"] = res_val
        if parsed_eq is not None and self.best_residuals:
            bad_eqs = {
                eq: {"best": self.best_residuals[eq], "current": val}
                for eq, val in parsed_eq.items()
                if eq in self.best_residuals and val > self.best_residuals[eq] * self.config.worsening_factor
            }
            if bad_eqs:
                worsened = True
                worsen_details["worsened_equations"] = bad_eqs

        if worsened:
            self.consecutive_worsening += 1
            if self.consecutive_worsening >= self.config.max_consecutive_worsening:
                self.halted = True
                self.halt_reason = "residual_worsening"
                if self.best_checkpoint_ref is not None:
                    worsen_details["rollback_checkpoint_ref"] = self.best_checkpoint_ref
                decision = RecoveryDecision(
                    action="halt_residual_worsening",
                    verdict=Verdict.FAIL.value,
                    reason=self.halt_reason,
                    attempt_number=self.attempts,
                    details=worsen_details,
                )
                self.history.append(decision)
                return decision
        elif current_residual is not None or parsed_eq is not None:
            self.consecutive_worsening = 0
            improved = False
            if current_residual is not None:
                res_val = float(current_residual)
                if self.best_residual is None or res_val < self.best_residual:
                    self.best_residual = res_val
                    improved = True
            if parsed_eq is not None:
                for eq, val in parsed_eq.items():
                    if eq not in self.best_residuals or val < self.best_residuals[eq]:
                        self.best_residuals[eq] = val
                        improved = True
            clean_ckpt = checkpoint_ref.strip() if isinstance(checkpoint_ref, str) and checkpoint_ref.strip() else None
            if clean_ckpt is not None and (improved or self.best_checkpoint_ref is None):
                self.best_checkpoint_ref = clean_ckpt

        # 7. Check attempt budget
        if self.attempts >= self.config.max_attempts:
            self.halted = True
            self.halt_reason = "attempt_budget_exhausted"
            decision = RecoveryDecision(
                action="halt_budget_exhausted",
                verdict=Verdict.FAIL.value,
                reason=self.halt_reason,
                attempt_number=self.attempts,
                details={"max_attempts": self.config.max_attempts},
            )
            self.history.append(decision)
            return decision

        # Permitted single-variable recovery step
        self.attempts += 1
        decision = RecoveryDecision(
            action="apply_single_variable_recovery",
            verdict=MECHANICAL_MAX_VERDICT.value,
            reason="permitted_bounded_attempt",
            attempt_number=self.attempts,
            details={"change": dict(changes)},
        )
        self.history.append(decision)
        return decision

"""Offline recovery decisions. Only the transaction executor may apply actions.

Feed the returned playbook the next event. Evidence reports cumulative recovery
wall time and the latest *stable* checkpoint, never a proposed checkpoint.
The caller freezes the dependency order of optional equations before recovery.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum, auto
from types import MappingProxyType

from omp_platform.verdicts import Verdict


class RecoveryPhase(StrEnum):
    BASELINE = auto()
    L1_DAMP = auto()
    L2_FIRST_ORDER = auto()
    L2_ENABLE_EQUATIONS = auto()
    RESTORE = auto()
    VERIFY_FINAL = auto()
    RECOVERED = auto()
    L3_DIAGNOSE = auto()
    STOPPED = auto()


class RecoveryEvent(StrEnum):
    DIVERGED = auto()
    STAGNATED = auto()
    STABLE = auto()
    ACTION_FAILED = auto()
    READBACK_OK = auto()
    READBACK_MISMATCH = auto()
    BUDGET_EXHAUSTED = auto()
    FINAL_CRITERIA_MET = auto()


def _finite(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _name(x: object) -> bool:
    return isinstance(x, str) and bool(x.strip())


def _freeze(obj, *names: str) -> None:
    for name in names:
        object.__setattr__(obj, name, MappingProxyType(dict(getattr(obj, name))))


_SECOND_ORDER = ("second-order", "second-order-upwind")


@dataclass(frozen=True)
class SolverBaseline:
    schemes: Mapping[str, str]
    tolerances: Mapping[str, float]
    equations: tuple[str, ...]
    urf: Mapping[str, float]
    cfl: float | None
    pseudo_transient: bool
    amg_settings: Mapping[str, str]
    time_step_s: float | None
    settings_sha256: str

    def __post_init__(self):
        _freeze(self, "schemes", "tolerances", "urf", "amg_settings")
        object.__setattr__(self, "equations", tuple(self.equations))
        if not self.schemes or any(v not in _SECOND_ORDER for v in self.schemes.values()):
            raise ValueError("REC_BASELINE_NOT_SECOND_ORDER")
        if (
            not self.equations or len(set(self.equations)) != len(self.equations)
            or set(self.equations) != self.tolerances.keys()
            or not all(_name(k) for k in (*self.schemes, *self.equations, *self.urf, *self.amg_settings))
            or any(not _finite(v) or v <= 0 for v in self.tolerances.values())
            or any(not _finite(v) or not 0 < v <= 1 for v in self.urf.values())
            or any(v is not None and (not _finite(v) or v <= 0) for v in (self.cfl, self.time_step_s))
            or not isinstance(self.pseudo_transient, bool)
            or not all(map(_name, self.amg_settings.values()))
            or not _name(self.settings_sha256) or not re.fullmatch("[a-fA-F0-9]{64}", self.settings_sha256)
        ):
            raise ValueError("REC_BASELINE_INVALID")


@dataclass(frozen=True)
class RecoveryBudget:
    max_attempts: int = 3
    max_l1_attempts: int = 2
    max_l2_attempts: int = 1
    max_consecutive_worsening: int = 2
    worsening_factor: float = 1.05
    max_extra_iterations: int = 100
    max_wall_s: float = 600.0
    final_validation_iterations: int = 10
    warmup_iterations: int = 1

    def __post_init__(self):
        limits = (self.max_attempts, self.max_l1_attempts, self.max_l2_attempts, self.max_extra_iterations)
        counts = (self.max_consecutive_worsening, self.final_validation_iterations, self.warmup_iterations)
        if (
            any(type(n) is not int or n < 0 for n in limits)
            or any(type(n) is not int or n < 1 for n in counts)
            or not _finite(self.worsening_factor) or self.worsening_factor <= 1
            or not _finite(self.max_wall_s) or self.max_wall_s < 0
        ):
            raise ValueError("REC_BUDGET_INVALID")


@dataclass(frozen=True)
class RecoveryEvidence:
    residuals: Mapping[str, float] = field(default_factory=dict)
    monitor_values: Mapping[str, float] = field(default_factory=dict)
    observed_schemes: Mapping[str, str] = field(default_factory=dict)
    observed_tolerances: Mapping[str, float] = field(default_factory=dict)
    observed_equations: tuple[str, ...] = ()
    settings_sha256: str = ""
    solved_iterations_after_restore: int = 0
    divergence_xyz: tuple[float, float, float] | None = None
    worst_cell_id: str | None = None
    worst_cell_zone: str | None = None
    worst_cell_quality: float | None = None
    checkpoint_id: str | None = None
    elapsed_wall_s: float = 0.0

    def __post_init__(self):
        _freeze(self, "residuals", "monitor_values", "observed_schemes", "observed_tolerances")
        object.__setattr__(self, "observed_equations", tuple(self.observed_equations))
        if self.divergence_xyz is not None:
            object.__setattr__(self, "divergence_xyz", tuple(self.divergence_xyz))


class RecoveryAction:
    """Closed set of numerical instructions emitted by the playbook."""


@dataclass(frozen=True)
class RestoreCheckpoint(RecoveryAction):
    checkpoint_id: str


@dataclass(frozen=True)
class SetURF(RecoveryAction):
    equation: str
    value: float


@dataclass(frozen=True)
class SetCFL(RecoveryAction):
    value: float


@dataclass(frozen=True)
class SetPseudoTransient(RecoveryAction):
    enabled: bool


@dataclass(frozen=True)
class SetAMG(RecoveryAction):
    equation: str
    setting: str


@dataclass(frozen=True)
class SetScheme(RecoveryAction):
    equation: str
    scheme: str


@dataclass(frozen=True)
class EnableEquation(RecoveryAction):
    equation: str
    enabled: bool = True


@dataclass(frozen=True)
class RestoreBaseline(RecoveryAction):
    baseline: SolverBaseline


@dataclass(frozen=True)
class ReadbackSettings(RecoveryAction):
    pass


@dataclass(frozen=True)
class Advance(RecoveryAction):
    iterations: int


@dataclass(frozen=True)
class CollectDiagnostics(RecoveryAction):
    pass


@dataclass(frozen=True)
class Stop(RecoveryAction):
    reason: str


@dataclass(frozen=True)
class Diagnostics:
    divergence_xyz: tuple[float, float, float] | None = None
    worst_cell_id: str | None = None
    worst_cell_zone: str | None = None
    worst_cell_quality: float | None = None
    checkpoint_id: str | None = None

    @property
    def location_status(self) -> str:
        return "LOCATED" if self.divergence_xyz or self.worst_cell_id else "LOCATION_UNAVAILABLE"

    @property
    def location_verdict(self) -> str:
        return Verdict.UNKNOWN.value if self.location_status == "LOCATION_UNAVAILABLE" else Verdict.EVIDENCE_COMPLETE.value

    def observe(self, evidence: RecoveryEvidence) -> Diagnostics:
        xyz = evidence.divergence_xyz
        result = self
        if self.divergence_xyz is None and xyz and len(xyz) == 3 and all(map(_finite, xyz)):
            result = replace(result, divergence_xyz=xyz)
        if _name(evidence.checkpoint_id):
            result = replace(result, checkpoint_id=evidence.checkpoint_id)
        # Keep the cell attributes together. Never attach another cell's quality.
        quality = evidence.worst_cell_quality
        if _name(evidence.worst_cell_id) and (
            self.worst_cell_id is None
            or (_finite(quality) and (self.worst_cell_quality is None or quality < self.worst_cell_quality))
        ):
            result = replace(result, worst_cell_id=evidence.worst_cell_id,
                             worst_cell_zone=evidence.worst_cell_zone,
                             worst_cell_quality=quality if _finite(quality) else None)
        return result


def _readback_error(base: SolverBaseline, e: RecoveryEvidence) -> str | None:
    if any(v not in _SECOND_ORDER for v in e.observed_schemes.values()):
        return "FINAL_SCHEME_DOWNGRADED"
    if (
        e.observed_schemes != base.schemes or e.observed_tolerances != base.tolerances
        or e.observed_equations != base.equations or e.settings_sha256 != base.settings_sha256
    ):
        return "REC_RESTORE_MISMATCH"
    return None


@dataclass(frozen=True)
class RecoveryPlaybook:
    """A replayable snapshot. Only actions on the newly returned step are due.

    staged_equations lists explicitly approved optional equations in dependency
    order. The stable checkpoint must be compatible with the frozen baseline.
    Authorization consumes iterations even if the executor later fails.
    """
    baseline: SolverBaseline
    budget: RecoveryBudget = RecoveryBudget()
    staged_equations: tuple[str, ...] = ()
    allow_pseudo_transient: bool = False
    allow_conservative_amg: bool = False

    phase: RecoveryPhase = RecoveryPhase.BASELINE
    actions: tuple[RecoveryAction, ...] = ()
    history: tuple[RecoveryAction, ...] = ()
    reason: str = ""
    diagnostics: Diagnostics = Diagnostics()
    l1_attempts: int = 0
    l2_attempts: int = 0
    enabled_count: int = 0
    extra_iterations: int = 0
    elapsed_wall_s: float = 0.0
    previous: tuple[tuple[str, float], ...] = ()
    worsening: tuple[tuple[str, int], ...] = ()

    def __post_init__(self):
        staged = tuple(self.staged_equations)
        object.__setattr__(self, "staged_equations", staged)
        essential = {"continuity", "pressure", "momentum", "x-velocity", "y-velocity", "z-velocity"}
        if (not set(staged) < set(self.baseline.equations) or len(set(staged)) != len(staged)
                or essential.intersection(staged)
                or type(self.allow_pseudo_transient) is not bool or type(self.allow_conservative_amg) is not bool):
            raise ValueError("REC_INVALID_STRATEGY")

    @property
    def attempts(self) -> int:
        return self.l1_attempts + self.l2_attempts

    def _emit(self, phase: RecoveryPhase, *actions: RecoveryAction, **changes) -> RecoveryPlaybook:
        cost = sum(a.iterations for a in actions if isinstance(a, Advance))
        return replace(self, phase=phase, actions=actions, history=self.history + actions,
                       extra_iterations=self.extra_iterations + cost, **changes)

    def _diagnose(self, reason: str) -> RecoveryPlaybook:
        return self._emit(RecoveryPhase.L3_DIAGNOSE, CollectDiagnostics(), reason=reason)

    def _damping(self) -> list[RecoveryAction]:
        base = self.baseline
        urf_factor, cfl_factor = (0.75, 0.50) if not self.l1_attempts else (0.50, 0.25)
        actions: list[RecoveryAction] = [
            SetURF(k, v * urf_factor) for k, v in sorted(base.urf.items())
        ]
        if base.cfl is not None:
            actions.append(SetCFL(base.cfl * cfl_factor))
        if self.allow_pseudo_transient and not base.pseudo_transient and base.time_step_s is None:
            actions.append(SetPseudoTransient(True))
        if self.allow_conservative_amg:
            actions.extend(SetAMG(k, "conservative") for k in sorted(base.amg_settings))
        return actions

    def _attempt(self) -> RecoveryPlaybook:
        b = self.budget
        if self.attempts >= b.max_attempts:
            return self._diagnose("REC_ATTEMPTS_EXHAUSTED")
        remaining = b.max_extra_iterations - self.extra_iterations - b.final_validation_iterations
        warmup = Advance(b.warmup_iterations)
        if remaining < warmup.iterations:
            return self._diagnose("REC_ITERATION_BUDGET")
        if not self.l2_attempts and self.l1_attempts < b.max_l1_attempts:
            actions = self._damping()
            if actions:
                return self._emit(RecoveryPhase.L1_DAMP, *actions, warmup,
                                  l1_attempts=self.l1_attempts + 1)
        if self.l2_attempts >= b.max_l2_attempts:
            return self._diagnose("REC_ATTEMPTS_EXHAUSTED")
        if remaining < (1 + len(self.staged_equations)) * warmup.iterations:
            return self._diagnose("REC_ITERATION_BUDGET")
        checkpoint = self.diagnostics.checkpoint_id
        if checkpoint is None:
            return self._diagnose("REC_CHECKPOINT_MISSING")
        return self._emit(
            RecoveryPhase.L2_FIRST_ORDER, RestoreCheckpoint(checkpoint),
            *(SetScheme(k, "first-order-upwind") for k in sorted(self.baseline.schemes)),
            *(EnableEquation(k, False) for k in reversed(self.staged_equations)),
            warmup, l2_attempts=self.l2_attempts + 1, enabled_count=0,
        )

    def _stable(self) -> RecoveryPlaybook:
        if self.phase == RecoveryPhase.BASELINE:
            return self._emit(self.phase)
        if self.phase in (RecoveryPhase.L2_FIRST_ORDER, RecoveryPhase.L2_ENABLE_EQUATIONS):
            if self.enabled_count < len(self.staged_equations):
                return self._emit(RecoveryPhase.L2_ENABLE_EQUATIONS,
                                  EnableEquation(self.staged_equations[self.enabled_count]),
                                  Advance(self.budget.warmup_iterations), enabled_count=self.enabled_count + 1)
        elif self.phase != RecoveryPhase.L1_DAMP:
            return self._diagnose("FINAL_ACCURACY_UNVERIFIED")
        return self._emit(RecoveryPhase.RESTORE, RestoreBaseline(self.baseline), ReadbackSettings())

    def _final(self, e: RecoveryEvidence) -> RecoveryPlaybook:
        if error := _readback_error(self.baseline, e):
            return self._diagnose(error)
        if self.phase not in (RecoveryPhase.BASELINE, RecoveryPhase.VERIFY_FINAL):
            return self._diagnose("FINAL_ACCURACY_UNVERIFIED")
        if self.phase == RecoveryPhase.VERIFY_FINAL and (
            type(e.solved_iterations_after_restore) is not int
            or e.solved_iterations_after_restore != self.budget.final_validation_iterations
        ):
            return self._diagnose("FINAL_ACCURACY_UNVERIFIED")
        if any(k not in e.residuals or e.residuals[k] > limit for k, limit in self.baseline.tolerances.items()):
            return self._diagnose("FINAL_ACCURACY_UNVERIFIED")
        return self._emit(RecoveryPhase.RECOVERED if self.attempts else RecoveryPhase.BASELINE)

    def _observe(self, e: RecoveryEvidence) -> RecoveryPlaybook:
        # Compare successive solves per equation. Missing or settings-only
        # observations cannot erase an existing streak.
        previous, counts = dict(self.previous), dict(self.worsening)
        for k, v in sorted(e.residuals.items()):
            if k in previous and v > previous[k] * self.budget.worsening_factor:
                counts[k] = counts.get(k, 0) + 1
            else:
                counts[k] = 0
            previous[k] = v
        return replace(self, previous=tuple(previous.items()), worsening=tuple(counts.items()))

    def step(self, event: RecoveryEvent, evidence: RecoveryEvidence) -> RecoveryPlaybook:
        """Advance once. The event after L3 supplies any last diagnostic evidence."""
        if self.phase in (RecoveryPhase.STOPPED, RecoveryPhase.RECOVERED):
            raise ValueError("REC_TERMINAL")
        e, b = evidence, self.budget
        state = replace(self, diagnostics=self.diagnostics.observe(e))
        if self.phase == RecoveryPhase.L3_DIAGNOSE:
            return state._emit(RecoveryPhase.STOPPED, Stop(self.reason))
        if any(not _finite(v) or v < 0 for v in e.residuals.values()):
            return state._diagnose("REC_INVALID_RESIDUAL")
        if not all(map(_finite, e.monitor_values.values())):
            return state._diagnose("REC_INVALID_MONITOR")
        # Warmup can change schemes and active equations, never residual limits.
        for name, limit in e.observed_tolerances.items():
            if not _finite(limit) or limit <= 0:
                return state._diagnose("REC_RESTORE_MISMATCH")
            if name in self.baseline.tolerances and limit > self.baseline.tolerances[name]:
                return state._diagnose("TOLERANCE_RELAXED")
        if (event == RecoveryEvent.BUDGET_EXHAUSTED or not _finite(e.elapsed_wall_s)
                or not self.elapsed_wall_s <= e.elapsed_wall_s < b.max_wall_s):
            return state._diagnose("REC_BUDGET_EXHAUSTED")
        state = replace(state, elapsed_wall_s=e.elapsed_wall_s)
        if event in (RecoveryEvent.READBACK_OK, RecoveryEvent.READBACK_MISMATCH):
            if error := _readback_error(self.baseline, e):
                return state._diagnose(error)
            if event == RecoveryEvent.READBACK_MISMATCH or self.phase != RecoveryPhase.RESTORE:
                return state._diagnose("REC_RESTORE_MISMATCH")
            if type(e.solved_iterations_after_restore) is not int or e.solved_iterations_after_restore != 0:
                return state._diagnose("FINAL_ACCURACY_UNVERIFIED")
            return state._emit(RecoveryPhase.VERIFY_FINAL, Advance(b.final_validation_iterations))
        if event == RecoveryEvent.ACTION_FAILED:
            return state._diagnose("REC_ACTION_FAILED")
        state = state._observe(e)
        if any(n >= b.max_consecutive_worsening for _, n in state.worsening):
            return state._diagnose("REC_RESIDUAL_WORSENING")
        if event == RecoveryEvent.FINAL_CRITERIA_MET:
            return state._final(e)
        if event in (RecoveryEvent.DIVERGED, RecoveryEvent.STAGNATED):
            if self.phase == RecoveryPhase.RESTORE:
                return state._diagnose("REC_RESTORE_MISMATCH")
            return state._attempt()
        if event == RecoveryEvent.STABLE and e.residuals:
            return state._stable()
        return state._diagnose("REC_INVALID_EVENT")

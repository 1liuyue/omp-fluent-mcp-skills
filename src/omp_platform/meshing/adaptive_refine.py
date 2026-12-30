"""Topology-independent refinement from measured wall and cell samples.

All lengths are SI. A caller supplies the last verified mesh and the budget
prediction. Only the active digest in a successful handoff may be promoted.
"""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass
from enum import StrEnum

from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .h5_audit import MESH_PROFILES, MeshProfile, evaluate_mesh_quality
from .intent_compiler import MeshError


class StopReason(StrEnum):
    CONVERGED = "CONVERGED"
    BUDGET_EXCEEDED = "BUDGET_EXCEEDED"
    MAX_ITERATIONS = "MAX_ITERATIONS"
    INVALID_FEEDBACK = "INVALID_FEEDBACK"
    QUALITY_DEGRADED = "QUALITY_DEGRADED"


class RefinementError(MeshError):
    verdict = Verdict.BLOCKED

    def __init__(self, code, active_sha256, reason=None):
        self.active_sha256 = active_sha256
        self.reason = reason
        super().__init__(code)


@dataclass(frozen=True)
class YPlusTarget:
    wall: str
    first_height_m: float
    target: float
    samples: tuple[tuple[float, float], ...]  # (y+, represented area in m²)
    total_area_m2: float
    quantile: float = 0.95
    min_coverage: float = 0.95
    alpha: float = 0.5
    max_factor: float = 2.0


@dataclass(frozen=True)
class GradientTarget:
    region: str
    center_m: tuple[float, ...]
    size_m: float
    gradient: tuple[float, ...]
    phi_ref: float
    threshold: float


@dataclass(frozen=True)
class WallUpdate:
    wall: str
    observed: float
    coverage: float
    target: float
    previous_m: float
    first_height_m: float


@dataclass(frozen=True)
class LocalControl:
    region: str
    indicator: float
    center_m: tuple[float, ...]
    radius_m: float
    size_m: float

    def as_local_sizing(self):
        return {
            "target": {"kind": "sphere", "center_m": list(self.center_m), "radius_m": self.radius_m},
            "size_m": self.size_m,
        }


@dataclass(frozen=True)
class RefinementPlan:
    active_sha256: str
    quality_gate: MeshProfile
    baseline: tuple[tuple[str, float], ...]
    imbalance: float
    max_cells: int
    predicted_cells: int
    walls: tuple[WallUpdate, ...]
    local: tuple[LocalControl, ...]
    reason: StopReason | None


@dataclass(frozen=True)
class Handoff:
    active_sha256: str
    verdict: Verdict
    reason: StopReason | None
    promoted: bool


def _finite(value):
    return type(value) in (float, int) and math.isfinite(value)


def _require(valid):
    if not valid:
        raise ValueError("INVALID_FEEDBACK")


def _wall(t):
    _require(isinstance(t.wall, str) and t.wall.strip() and t.samples)
    _require(
        all(
            _finite(v) and v > 0
            for v in (
                t.first_height_m,
                t.target,
                t.total_area_m2,
                t.quantile,
                t.min_coverage,
                t.alpha,
                t.max_factor,
            )
        )
    )
    _require(max(t.quantile, t.min_coverage, t.alpha) <= 1 and t.max_factor > 1)
    for y, area in t.samples:
        _require(_finite(y) and y >= 0 and _finite(area) and area > 0)
    measured = math.fsum(a for _, a in t.samples)
    coverage = measured / t.total_area_m2
    _require(t.min_coverage <= coverage <= 1 + 1e-12)
    # Inverse area-weighted empirical CDF, including the last bin at q=1.
    cumulative = 0.0
    for observed, area in sorted(t.samples):
        cumulative += area
        if cumulative >= measured * t.quantile:
            break
    _require(observed > 0)
    factor = min(t.max_factor, max(1 / t.max_factor, (t.target / observed) ** t.alpha))
    height = t.first_height_m * factor
    _require(_finite(height) and height > 0)
    _require(
        observed == t.target
        or (height < t.first_height_m if observed > t.target else height > t.first_height_m)
    )
    return WallUpdate(t.wall, observed, coverage, t.target, t.first_height_m, height)


def _controls(targets):
    for t in targets:
        _require(isinstance(t.region, str) and t.region.strip())
        _require(len(t.gradient) == len(t.center_m) in (2, 3))
        _require(all(map(_finite, (*t.gradient, *t.center_m))))
        _require(
            all(_finite(v) and v > 0 for v in (t.phi_ref, t.size_m))
            and _finite(t.threshold)
            and t.threshold >= 0
        )
        indicator = t.size_m * math.hypot(*t.gradient) / t.phi_ref
        _require(_finite(indicator))
        if indicator > t.threshold:
            center = tuple(t.center_m) + (0.0,) * (3 - len(t.center_m))
            _require(t.size_m / 2 > 0)
            yield LocalControl(t.region, indicator, center, t.size_m, t.size_m / 2)


def _budget(active, count, maximum):
    if type(count) is not int or count <= 0 or type(maximum) is not int or maximum <= 0:
        raise RefinementError("INVALID_FEEDBACK", active, StopReason.INVALID_FEEDBACK)
    if count > maximum:
        raise RefinementError("REFINE_CELL_BUDGET_EXCEEDED", active, StopReason.BUDGET_EXCEEDED)


def _qualified(metrics, gate):
    return evaluate_mesh_quality(metrics, profile=gate)["overall_verdict"] == MECHANICAL_MAX_VERDICT


def plan_adaptive_refinement(
    *,
    active_sha256: str,
    previous_metrics,
    previous_imbalance: float,
    max_cells: int,
    predicted_cells: int,
    walls=(),
    gradients=(),
    iteration=0,
    max_iterations=5,
    profile="internal-steady-rans",
):
    """Plan one iteration. A terminal plan cannot be submitted for promotion."""
    if not isinstance(active_sha256, str) or not re.fullmatch("[0-9a-f]{64}", active_sha256):
        raise RefinementError("MESH_DIGEST_MISMATCH", None)
    _budget(active_sha256, predicted_cells, max_cells)
    gate = MESH_PROFILES[profile]
    try:
        _require(_qualified(previous_metrics, gate))
        _require(_finite(previous_imbalance) and previous_imbalance >= 0)
        _require(
            type(iteration) is int and type(max_iterations) is int and iteration >= 0 and max_iterations > 0
        )
        walls, gradients = tuple(walls), tuple(gradients)
        _require(walls or gradients)
        updates = tuple(map(_wall, walls))
        _require(len({u.wall for u in updates}) == len(updates))
        controls = tuple(_controls(gradients))
    except (TypeError, AttributeError, ValueError, ArithmeticError) as exc:
        raise RefinementError("INVALID_FEEDBACK", active_sha256, StopReason.INVALID_FEEDBACK) from exc
    reason = None
    if all(u.observed == u.target for u in updates) and not controls:
        reason = StopReason.CONVERGED
    elif iteration >= max_iterations:
        reason = StopReason.MAX_ITERATIONS
    keys = ["min_orthogonal_quality", "max_skewness"]
    if gate.max_aspect_ratio is not None:
        keys.append("max_aspect_ratio")
    baseline = tuple((k, previous_metrics[k]) for k in keys)
    return RefinementPlan(
        active_sha256,
        gate,
        baseline,
        previous_imbalance,
        max_cells,
        predicted_cells,
        updates,
        controls,
        reason,
    )


def verify_refined_mesh_handoff(
    plan: RefinementPlan,
    *,
    mesh_bytes: bytes,
    mesh_sha256=None,
    actual_cells: int,
    metrics,
    imbalance: float,
    first_heights_m=None,
):
    """Recompute the digest and gate. Rejections always retain the previous mesh."""
    old = plan.active_sha256
    if plan.reason is not None:
        raise RefinementError("REFINE_TERMINATED", old, plan.reason)
    _budget(old, plan.predicted_cells, plan.max_cells)
    _budget(old, actual_cells, plan.max_cells)
    if (
        not isinstance(mesh_bytes, bytes)
        or not mesh_bytes
        or mesh_sha256 == old
        or hashlib.sha256(mesh_bytes).hexdigest() != mesh_sha256
    ):
        raise RefinementError("MESH_DIGEST_MISMATCH", old)
    for update in plan.walls:
        actual = (first_heights_m or {}).get(update.wall)
        if not _finite(actual) or actual <= 0:
            raise RefinementError("INVALID_FEEDBACK", old, StopReason.INVALID_FEEDBACK)
        if (update.observed > update.target and actual >= update.previous_m) or (
            update.observed < update.target and actual <= update.previous_m
        ):
            raise RefinementError("REFINE_WRONG_DIRECTION", old)
        if not math.isclose(actual, update.first_height_m, rel_tol=1e-9):
            raise RefinementError("REFINE_HEIGHT_DRIFT", old)
    if (
        not metrics
        or not _qualified(metrics, plan.quality_gate)
        or not _finite(imbalance)
        or not 0 <= imbalance <= plan.imbalance
        or any(metrics[k] < v if k == "min_orthogonal_quality" else metrics[k] > v for k, v in plan.baseline)
    ):
        return Handoff(old, Verdict.BLOCKED, StopReason.QUALITY_DEGRADED, False)
    return Handoff(mesh_sha256, MECHANICAL_MAX_VERDICT, None, True)

"""Shared Fluent 24.2 SP0 boundary and wall-momentum adapter for v2 and v3 kernels.

Unifies orthogonal `wall_motion` (`stationary` / `moving` + `wall_velocity_m_s`)
and `shear_condition` (`no-slip` / `specified-shear` + optional `shear_stress_pa`)
so both open external-aerodynamics moving grounds and closed lid-driven cavities
use one identical write/readback path.
"""
from __future__ import annotations

from collections.abc import Callable
import math
import re
from typing import Any


def same_value(key: str, expected: Any, actual: Any) -> None:
    if type(expected) in (int, float):
        matches = type(actual) in (float, int) and math.isclose(
            float(expected), float(actual), rel_tol=1e-7, abs_tol=1e-12
        )
    else:
        matches = type(expected) is type(actual) and expected == actual
    if not matches:
        raise ValueError(f"{key}: expected {expected!r}, observed {actual!r}")


WriteGuard = Callable[[], None] | None


def write_guard(write: bool, guard: WriteGuard) -> WriteGuard:
    """Only the callback authorizes a mutation. None selects identical-path readback."""
    if write and not callable(guard):
        raise ValueError("missing_write_guard")
    return guard if write else None


def setting_node(node: Any, expected: Any, guard: WriteGuard, key: str) -> Any:
    actual = node.get_state()
    if guard is not None and actual != expected:
        guard()
        node.set_state(expected)
        actual = node.get_state()
    same_value(key, expected, actual)
    return actual


def choice_node(node: Any, label: str, guard: WriteGuard, key: str) -> Any:
    def _canonical(value: str) -> str:
        return re.sub("[^a-z0-9]", "", value.lower())

    allowed = [v for v in node.allowed_values() if _canonical(v) == _canonical(label)]
    if len(allowed) != 1:
        raise ValueError(f"{key}: unavailable or ambiguous selector {label}")
    return setting_node(node, allowed[0], guard, key)


def apply_wall_momentum(
    wall: Any,
    zone: str,
    condition: dict[str, Any],
    *,
    dimension: int,
    guard: WriteGuard,
    observed: dict[str, Any],
) -> None:
    """Apply and read back orthogonal wall_motion and shear_condition on a fluid-adjacent wall."""
    mom = wall.momentum
    shear_raw = condition.get("shear_condition", "no-slip")
    shear_label = "Specified Shear" if shear_raw == "specified-shear" else "No Slip"

    velocity = condition.get("wall_velocity_m_s")
    explicit_motion = condition.get("wall_motion")
    if explicit_motion == "moving" or (isinstance(velocity, (list, tuple)) and any(float(v) != 0.0 for v in velocity)):
        moving = True
        vel_vec = [float(v) for v in (velocity or [0.0] * dimension)]
    else:
        moving = False
        vel_vec = [0.0] * dimension

    if shear_raw == "specified-shear":
        observed[zone + ".shear"] = choice_node(mom.shear_condition, shear_label, guard, zone + ".shear")
        shear_stress = condition.get("shear_stress_pa")
        if shear_stress is not None:
            rows = getattr(mom, "shear_stress", None)
            if rows is not None and hasattr(rows, "get_size"):
                if guard is not None and rows.get_size() != len(shear_stress):
                    guard()
                    rows.resize(size=len(shear_stress))
                same_value(zone + ".shear_stress_count", len(shear_stress), rows.get_size())
                for axis, val in enumerate(shear_stress):
                    observed[f"{zone}.shear_stress_{axis}"] = setting_node(
                        rows[axis].value, float(val), guard, f"{zone}.shear_stress_{axis}"
                    )
            else:
                for axis, label in enumerate(("x", "y", "z")[:dimension]):
                    attr = f"shear_stress_{label}"
                    if hasattr(mom, attr):
                        observed[f"{zone}.shear_stress_{axis}"] = setting_node(
                            getattr(mom, attr).value, float(shear_stress[axis]), guard, f"{zone}.shear_stress_{axis}"
                        )
        return

    # No-slip wall: support stationary or translational moving wall (both open & closed domains)
    if hasattr(mom.shear_condition, "allowed_values"):
        observed[zone + ".shear"] = choice_node(mom.shear_condition, shear_label, guard, zone + ".shear")
    else:
        observed[zone + ".shear"] = setting_node(mom.shear_condition, shear_label, guard, zone + ".shear")

    if moving or hasattr(mom, "wall_motion"):
        motion_node = getattr(mom, "wall_motion", None)
        if motion_node is not None:
            motion_label = "Moving Wall" if moving else "Stationary Wall"
            if hasattr(motion_node, "allowed_values"):
                observed[zone + ".wall_motion"] = choice_node(motion_node, motion_label, guard, zone + ".wall_motion")
            else:
                observed[zone + ".wall_motion"] = setting_node(motion_node, motion_label, guard, zone + ".wall_motion")
        elif moving:
            raise ValueError(f"{zone}: wall.momentum lacks wall_motion node for moving wall")

    if moving:
        observed[zone + ".components"] = setting_node(mom.components, True, guard, zone + ".components")
        rows = mom.velocity_components
        if guard is not None and rows.get_size() != len(vel_vec):
            guard()
            rows.resize(size=len(vel_vec))
        same_value(zone + ".velocity_count", len(vel_vec), rows.get_size())
        for axis, component in enumerate(vel_vec):
            observed[f"{zone}.velocity_{axis}"] = setting_node(
                rows[axis].value, component, guard, f"{zone}.velocity_{axis}"
            )

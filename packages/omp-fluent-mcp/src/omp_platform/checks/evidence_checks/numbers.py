"""Numeric predicates shared by the evidence validator."""
import math
from typing import Any


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _numbers_close(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=1e-9, abs_tol=1e-12)


def _criterion_matches(value: float, operator: str, threshold: Any) -> bool:
    if operator == "<":
        return value < float(threshold)
    if operator == "<=":
        return value <= float(threshold)
    if operator == ">":
        return value > float(threshold)
    if operator == ">=":
        return value >= float(threshold)
    if operator == "==":
        return _numbers_close(value, float(threshold))
    if operator == "!=":
        return not _numbers_close(value, float(threshold))
    if operator == "abs<":
        return abs(value) < float(threshold)
    if operator == "abs<=":
        return abs(value) <= float(threshold)
    if operator == "between" and isinstance(threshold, list) and len(threshold) == 2:
        return float(threshold[0]) <= value <= float(threshold[1])
    if operator == "in" and isinstance(threshold, list):
        return any(_numbers_close(value, float(candidate)) for candidate in threshold)
    return False


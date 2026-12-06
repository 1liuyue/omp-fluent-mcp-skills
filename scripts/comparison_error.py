"""Reference-relative errors with an explicit, dimensional near-zero threshold."""
from __future__ import annotations

import math


def comparison_error(value: float, reference: float, units: str, near_zero: float) -> dict:
    if not units.strip() or not all(map(math.isfinite, (value, reference, near_zero))) or near_zero < 0:
        raise ValueError("finite observations, nonnegative near-zero threshold and units required")
    absolute = abs(value - reference)
    if not math.isfinite(absolute):
        raise ValueError("absolute error is not finite")
    relative = None if abs(reference) <= near_zero else absolute / abs(reference)
    if relative is not None and not math.isfinite(relative):
        raise ValueError("relative error is not finite")
    return {
        "absolute_error": absolute,
        "absolute_error_units": units,
        "relative_error": relative,
        "relative_error_reason": "absolute reference at or below the frozen near-zero threshold" if relative is None else None,
        "near_zero_threshold": near_zero,
    }

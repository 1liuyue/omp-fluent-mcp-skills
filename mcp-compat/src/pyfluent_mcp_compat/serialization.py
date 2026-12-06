"""JSON-safe conversion and bounded numeric summaries for MCP tool payloads.

Fluent returns numpy arrays, dataclasses and enums.  MCP payloads must be
plain JSON with ``allow_nan=False``; a non-finite value is reported as
``None`` and counted, never written as ``0``.
"""
from __future__ import annotations

from collections import deque
from dataclasses import asdict, is_dataclass
from enum import Enum
import math
from pathlib import Path
from typing import Any, Iterable


def _is_numpy(value: Any) -> bool:
    module = type(value).__module__
    return module == "numpy" or module.startswith("numpy.")


def _as_items(values: Any) -> list[Any]:
    if isinstance(values, (str, bytes, bytearray)):
        return [values]
    if isinstance(values, (list, tuple, deque)):
        return list(values)
    if _is_numpy(values):
        return list(values.reshape(-1)) if getattr(values, "ndim", 0) > 0 else [values.item()]
    return [values]


def jsonable(value: Any, *, max_items: int = 200, max_depth: int = 4) -> Any:
    """Return a JSON-safe copy of ``value``.

    ``NaN`` and infinities become ``None``.  Sequences and mappings are
    bounded by ``max_items``; ``max_depth`` bounds recursion.  Unknown
    objects become a short ``repr`` record instead of failing serialization.
    """
    if max_depth < 0:
        return {"repr": repr(value)[:200]}
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Enum):
        return jsonable(value.value, max_items=max_items, max_depth=max_depth - 1)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (bytes, bytearray)):
        return repr(bytes(value))[:200]
    if is_dataclass(value) and not isinstance(value, type):
        return jsonable(asdict(value), max_items=max_items, max_depth=max_depth - 1)
    if _is_numpy(value):
        if getattr(value, "ndim", 0) == 0:
            return jsonable(value.item(), max_items=max_items, max_depth=max_depth - 1)
        flat = list(value.reshape(-1))[:max_items]
        return [
            jsonable(item, max_items=max_items, max_depth=max_depth - 1)
            for item in flat
        ]
    if isinstance(value, dict):
        items = list(value.items())[:max_items]
        return {
            str(key): jsonable(item, max_items=max_items, max_depth=max_depth - 1)
            for key, item in items
        }
    if isinstance(value, (list, tuple, deque)):
        return [
            jsonable(item, max_items=max_items, max_depth=max_depth - 1)
            for item in list(value)[:max_items]
        ]
    return {"repr": repr(value)[:200]}


def finite_stats(values: Any) -> dict[str, Any]:
    """Summarize a scalar sequence without hiding non-finite values.

    Non-numeric entries are counted separately and excluded from numeric
    statistics.  ``min``/``max``/``mean`` are ``None`` when no finite value
    exists.
    """
    items = _as_items(values)
    finite: list[float] = []
    nan_count = 0
    inf_count = 0
    non_numeric_count = 0
    for item in items:
        try:
            number = float(item)
        except (TypeError, ValueError):
            non_numeric_count += 1
            continue
        if math.isnan(number):
            nan_count += 1
        elif math.isinf(number):
            inf_count += 1
        else:
            finite.append(number)
    total = len(items)
    return {
        "count": total,
        "finite_count": len(finite),
        "nan_count": nan_count,
        "inf_count": inf_count,
        "non_numeric_count": non_numeric_count,
        "min": min(finite) if finite else None,
        "max": max(finite) if finite else None,
        "mean": (sum(finite) / len(finite)) if finite else None,
    }


def sample_rows(values: Any, limit: int) -> dict[str, Any]:
    """Return the first ``limit`` rows plus their indices and the total count."""
    items = _as_items(values)
    bounded = max(0, min(int(limit), len(items)))
    return {
        "sample": jsonable(items[:bounded], max_items=bounded),
        "sample_indices": list(range(bounded)),
        "sample_limit": bounded,
        "total": len(items),
    }


def json_safe(value: Any) -> Any:
    """Convenience alias used where no item/depth bound is needed."""
    return jsonable(value)


__all__ = ["finite_stats", "json_safe", "jsonable", "sample_rows"]

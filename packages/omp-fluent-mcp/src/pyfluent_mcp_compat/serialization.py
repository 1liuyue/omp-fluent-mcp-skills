"""JSON-safe conversion and bounded numeric summaries for MCP tool payloads.

Fluent returns numpy arrays, dataclasses and enums.  MCP payloads must be
plain JSON with ``allow_nan=False``; a non-finite value is reported as
``None`` and counted, never written as ``0``.
"""
from __future__ import annotations

from collections import deque
from itertools import islice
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
        flat = value.flat[:max(0, max_items)]
        return [
            jsonable(item, max_items=max_items, max_depth=max_depth - 1)
            for item in flat
        ]
    if isinstance(value, dict):
        items = islice(value.items(), max(0, max_items))
        return {
            str(key): jsonable(item, max_items=max_items, max_depth=max_depth - 1)
            for key, item in items
        }
    if isinstance(value, (list, tuple, deque)):
        return [
            jsonable(item, max_items=max_items, max_depth=max_depth - 1)
            for item in islice(value, max(0, max_items))
        ]
    return {"repr": repr(value)[:200]}


def _array_stats(values: Any) -> dict[str, Any]:
    """Use bounded scratch space, including for strided vector components."""
    import numpy as np

    n = nan = inf = 0
    low = high = mean = None
    for start in range(0, values.size, 65536):
        chunk = np.asarray(values.flat[start:start + 65536], dtype=np.float64)
        nan += int(np.isnan(chunk).sum())
        inf += int(np.isinf(chunk).sum())
        valid = chunk[np.isfinite(chunk)]
        if not valid.size:
            continue
        lo, hi = float(valid.min()), float(valid.max())
        low = lo if low is None else min(low, lo)
        high = hi if high is None else max(high, hi)
        scale = max(abs(lo), abs(hi))
        avg = float((valid / scale).mean()) * scale if scale else 0.0
        total = n + valid.size
        mean = avg if not n else mean * (n / total) + avg * (valid.size / total)
        n = total
    return dict(count=int(values.size), finite_count=n, nan_count=nan, inf_count=inf,
                non_numeric_count=0, min=low, max=high, mean=mean)


def finite_stats(values: Any) -> dict[str, Any]:
    """Summarize a scalar sequence without hiding non-finite values.

    Non-numeric entries are counted separately and excluded from numeric
    statistics.  ``min``/``max``/``mean`` are ``None`` when no finite value
    exists.
    """
    if _is_numpy(values) and values.dtype.kind in "fiub":
        return _array_stats(values)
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
    items = values
    if not (isinstance(items, (list, tuple, deque)) or
            (_is_numpy(items) and items.ndim > 0)):
        items = _as_items(values)
    bounded = max(0, min(int(limit), len(items)))
    # Only the outer dimension counts against the row budget.
    rows = []
    for row in islice(items, bounded):
        if _is_numpy(row) and row.ndim:
            row = row.tolist()
        width = len(row) if isinstance(row, (tuple, list)) else 1
        rows.append(jsonable(row, max_items=width))
    return {
        "sample": rows,
        "sample_indices": list(range(bounded)),
        "sample_limit": bounded,
        "total": len(items),
    }


__all__ = ["finite_stats", "jsonable", "sample_rows"]

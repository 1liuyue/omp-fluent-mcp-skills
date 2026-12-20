"""Memory-safe vector sampling, chunked finite statistics, and incremental transcript reading."""
from __future__ import annotations

import codecs
import math
import re
from pathlib import Path
from typing import Any, Iterable

import numpy as np

_ITER_LINE_RE = re.compile(r"^\s*(\d+)\s+[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?")


def _sanitize_scalar(value: Any) -> tuple[Any, bool]:
    """Return (json_safe_value, is_non_finite)."""
    if isinstance(value, bool):
        return value, False
    if isinstance(value, (int, np.integer)):
        return int(value), False
    if isinstance(value, (float, np.floating)):
        fval = float(value)
        if math.isfinite(fval):
            return fval, False
        return None, True
    return value, False


def sample_vector_rows(values: Any, limit: int) -> dict[str, Any]:
    """Sample up to `limit` rows from a 1D or 2D array without truncating vector components.

    For NumPy arrays, slices `array[:n]` BEFORE `.tolist()` to avoid O(N) Python allocations.
    """
    n_limit = max(int(limit), 0)

    if isinstance(values, np.ndarray):
        if values.ndim == 0:
            raise ValueError("Expected a 1D or 2D array, got 0D scalar")
        if values.ndim > 2:
            raise ValueError(f"Expected a 1D or 2D array, got {values.ndim}D array")
        count = int(values.shape[0])
        components = int(values.shape[1]) if values.ndim == 2 else 1
        n = min(n_limit, count)
        sliced = values[:n].tolist()
    elif isinstance(values, (list, tuple)):
        count = len(values)
        n = min(n_limit, count)
        sliced = list(values[:n])
        if count > 0 and isinstance(values[0], (list, tuple, np.ndarray)):
            components = len(values[0])
        else:
            components = 1 if count > 0 else 0
    else:
        arr = np.asarray(values)
        return sample_vector_rows(arr, n_limit)

    non_finite_count = 0
    cleaned: list[Any] = []
    if sliced and isinstance(sliced[0], (list, tuple, np.ndarray)):
        for row in sliced:
            row_iter = row.tolist() if isinstance(row, np.ndarray) else row
            clean_row: list[Any] = []
            for elem in row_iter:
                safe_val, is_nf = _sanitize_scalar(elem)
                if is_nf:
                    non_finite_count += 1
                clean_row.append(safe_val)
            cleaned.append(clean_row)
    else:
        for elem in sliced:
            safe_val, is_nf = _sanitize_scalar(elem)
            if is_nf:
                non_finite_count += 1
            cleaned.append(safe_val)

    return {
        "sample": cleaned,
        "sample_indices": list(range(n)),
        "sample_limit": n,
        "component_count": components,
        "total": count,
        "non_finite_in_sample": non_finite_count,
    }


def finite_stats(values: Any, *, chunk_size: int = 1_000_000) -> dict[str, Any]:
    """Compute honest summary statistics over large numeric arrays or mixed iterables.

    - Uses chunked vectorized NumPy evaluation for numeric arrays to bound peak memory.
    - Preserves general Python path for mixed / non-numeric inputs.
    - Never substitutes 0 for missing or non-finite values (`min`/`max`/`mean` are None when empty).
    """
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    if isinstance(values, np.ndarray) and values.dtype.kind in ("i", "u", "f"):
        flat = values.reshape(-1)
        total = int(flat.size)
        if total == 0:
            return {
                "count": 0,
                "finite_count": 0,
                "nan_count": 0,
                "inf_count": 0,
                "non_numeric_count": 0,
                "min": None,
                "max": None,
                "mean": None,
            }
        finite_count = 0
        nan_count = 0
        inf_count = 0
        running_sum = 0.0
        running_min: float | None = None
        running_max: float | None = None

        for start in range(0, total, chunk_size):
            chunk = np.asarray(flat[start : start + chunk_size], dtype=np.float64)
            is_nan = np.isnan(chunk)
            is_inf = np.isinf(chunk)
            is_fin = ~(is_nan | is_inf)

            nan_count += int(is_nan.sum())
            inf_count += int(is_inf.sum())
            valid = chunk[is_fin]
            if valid.size:
                finite_count += int(valid.size)
                running_sum += float(valid.sum())
                c_min = float(valid.min())
                c_max = float(valid.max())
                running_min = c_min if running_min is None else min(running_min, c_min)
                running_max = c_max if running_max is None else max(running_max, c_max)

        return {
            "count": total,
            "finite_count": finite_count,
            "nan_count": nan_count,
            "inf_count": inf_count,
            "non_numeric_count": 0,
            "min": running_min,
            "max": running_max,
            "mean": (running_sum / finite_count) if finite_count else None,
        }

    # General iterable path (handles strings, None, bool, mixed numbers)
    iterable: Iterable[Any] = values.reshape(-1).tolist() if isinstance(values, np.ndarray) else values
    total = 0
    finite_count = 0
    nan_count = 0
    inf_count = 0
    non_numeric_count = 0
    running_sum = 0.0
    running_min = None
    running_max = None

    for item in iterable:
        total += 1
        if isinstance(item, bool) or not isinstance(item, (int, float, np.integer, np.floating)):
            non_numeric_count += 1
            continue
        fval = float(item)
        if math.isnan(fval):
            nan_count += 1
        elif math.isinf(fval):
            inf_count += 1
        else:
            finite_count += 1
            running_sum += fval
            running_min = fval if running_min is None else min(running_min, fval)
            running_max = fval if running_max is None else max(running_max, fval)

    return {
        "count": total,
        "finite_count": finite_count,
        "nan_count": nan_count,
        "inf_count": inf_count,
        "non_numeric_count": non_numeric_count,
        "min": running_min,
        "max": running_max,
        "mean": (running_sum / finite_count) if finite_count else None,
    }


class IncrementalTranscriptReader:
    """Offset-tracked incremental transcript reader resilient to GBK multi-byte splits and rotation."""

    def __init__(self, path: str | Path, *, encoding: str = "gbk") -> None:
        self.path = Path(path)
        self.encoding = encoding
        self.offset: int = 0
        self._decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
        self._partial_line: str = ""
        self.last_iteration: int | None = None
        self.reset_count: int = 0

    def _reset_stream(self) -> None:
        self.offset = 0
        self._decoder = codecs.getincrementaldecoder(self.encoding)(errors="replace")
        self._partial_line = ""

    def read_new_lines(self) -> dict[str, Any]:
        """Read only complete newly appended lines since the previous call."""
        if not self.path.is_file():
            return {
                "lines": [],
                "offset": self.offset,
                "truncated_or_rotated": False,
                "iteration_reset": False,
                "last_iteration": self.last_iteration,
            }

        file_size = self.path.stat().st_size
        truncated_or_rotated = False
        if file_size < self.offset:
            self._reset_stream()
            truncated_or_rotated = True

        with self.path.open("rb") as stream:
            stream.seek(self.offset)
            chunk = stream.read()
            self.offset += len(chunk)

        decoded = self._decoder.decode(chunk, final=False) if chunk else ""
        combined = self._partial_line + decoded

        lines: list[str] = []
        if "\n" in combined:
            parts = combined.split("\n")
            self._partial_line = parts[-1]
            lines = [line.rstrip("\r") for line in parts[:-1]]
        else:
            self._partial_line = combined

        iteration_reset = False
        for line in lines:
            match = _ITER_LINE_RE.match(line)
            if match:
                iter_num = int(match.group(1))
                if self.last_iteration is not None and iter_num < self.last_iteration:
                    self.reset_count += 1
                    iteration_reset = True
                self.last_iteration = iter_num

        return {
            "lines": lines,
            "offset": self.offset,
            "truncated_or_rotated": truncated_or_rotated,
            "iteration_reset": iteration_reset,
            "last_iteration": self.last_iteration,
        }

    def flush(self) -> list[str]:
        """Flush any remaining buffered partial line and decoder state at EOF."""
        tail = self._decoder.decode(b"", final=True)
        rem = (self._partial_line + tail).rstrip("\r")
        self._partial_line = ""
        return [rem] if rem else []

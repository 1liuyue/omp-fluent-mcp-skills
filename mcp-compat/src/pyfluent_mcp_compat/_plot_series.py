"""Series parsing, unit checks, and normalization for the XY plot adapter."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from typing import Any, Literal, NotRequired, TypedDict

from ._units import canonical_unit as _canonical_unit
from .error_receipt import error_envelope, recovery_directive

_DATA_SUFFIXES = frozenset({".csv", ".json"})

_SUPPORTED_SERIES_KINDS = ("line", "scatter", "bar", "histogram", "spectrum")


class PlotSeries(TypedDict):
    source: str
    label: str
    kind: NotRequired[Literal["line", "scatter", "bar", "histogram", "spectrum"]]
    x: NotRequired[list[float | str]]
    y: NotRequired[list[float]]
    x_col: NotRequired[str]
    y_col: NotRequired[str]
    bins: NotRequired[int]
    sort_x: NotRequired[bool]
    annotate: NotRequired[bool]
    annotate_fmt: NotRequired[str]
    x_units: NotRequired[str]
    y_units: NotRequired[str]


def _error(
    code: str,
    message: str,
    *,
    error_class: str = "precondition",
    recovery_kind: str = "fix_arguments",
    **details: Any,
) -> dict[str, Any]:
    return error_envelope(
        error_code=code,
        message=message,
        error_class=error_class,
        recovery=recovery_directive(recovery_kind),
        **details,
    )




def _numbers(values: Any, label: str) -> list[float] | dict[str, Any]:
    if not isinstance(values, (list, tuple)):
        return _error("invalid_arguments", f"{label} must be a list of numbers", argument=label)
    try:
        result = [float(value) for value in values]
    except (TypeError, ValueError):
        return _error("invalid_arguments", f"{label} must contain only numbers", argument=label)
    if not all(math.isfinite(value) for value in result):
        return _error(
            "invalid_arguments", f"{label} must contain only finite values", argument=label
        )
    return result


def _resolve_source_file(
    source: str, source_run_dir: str | None
) -> tuple[Path | None, dict[str, Any] | None]:
    """Return an existing data-file path when ``source`` names a CSV/JSON file."""
    text = source.strip()
    candidate = Path(text).expanduser()
    if candidate.suffix.lower() not in _DATA_SUFFIXES:
        return None, None
    if not candidate.is_absolute():
        base = Path(source_run_dir).expanduser() if source_run_dir else Path.cwd()
        candidate = base / candidate
    resolved = candidate.resolve()
    if not resolved.is_file():
        return None, _error(
            "input_missing",
            f"series source data file does not exist: {resolved}",
            argument="series.source",
            source=source,
            resolved= str(resolved),
        )
    return resolved, None


def _parse_x_column(
    raw_x: list[Any], *, allow_categorical: bool
) -> tuple[list[float], list[str] | None]:
    try:
        return [float(val) for val in raw_x], None
    except (TypeError, ValueError):
        if not allow_categorical:
            raise
        labels = [str(val).strip() for val in raw_x]
        if not labels or not all(labels):
            raise ValueError("categorical bar labels must be non-empty strings")
        return [float(idx) for idx in range(len(labels))], labels


def _read_xy_file(
    path: Path,
    source: str,
    *,
    x_col: str = "x",
    y_col: str = "y",
    need_x: bool = True,
    allow_categorical_x: bool = False,
) -> tuple[list[float], list[float], list[str] | None] | dict[str, Any]:
    """Read x/y arrays (and optional categorical bar labels) from CSV or JSON."""
    x_labels: list[str] | None = None
    try:
        if path.suffix.lower() == ".csv":
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                fields = set(reader.fieldnames or [])
                required = {x_col, y_col} if need_x else {y_col}
                if not required.issubset(fields):
                    raise ValueError(f"CSV needs columns {sorted(required)}")
                rows = list(reader)
                if need_x:
                    xs, x_labels = _parse_x_column(
                        [row[x_col] for row in rows], allow_categorical=allow_categorical_x
                    )
                else:
                    xs = []
                ys = [float(row[y_col]) for row in rows]
        else:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                columns = data.get("columns", data)
                if need_x:
                    raw_x = list(columns[x_col])
                    raw_y = list(columns[y_col])
                    if len(raw_x) != len(raw_y):
                        raise ValueError("JSON x/y column lengths differ")
                    xs, x_labels = _parse_x_column(raw_x, allow_categorical=allow_categorical_x)
                    ys = [float(val) for val in raw_y]
                else:
                    xs = []
                    ys = [float(val) for val in columns[y_col]]
            elif isinstance(data, list):
                if need_x and x_col == "x" and y_col == "y":
                    xs, x_labels = _parse_x_column(
                        [row[0] for row in data], allow_categorical=allow_categorical_x
                    )
                    ys = [float(row[1]) for row in data]
                elif not need_x and all(not isinstance(row, (list, tuple, dict)) for row in data):
                    xs = []
                    ys = [float(row) for row in data]
                else:
                    raise ValueError("JSON list requires [x, y] pairs or a 1D list for histogram")
            else:
                raise ValueError("JSON must be an object with column arrays or a list")
    except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
        return _error(
            "invalid_arguments",
            f"cannot read x/y from series source {source!r}: {exc}",
            argument="series.source",
            source=source,
        )
    if not ys or (need_x and len(xs) != len(ys)) or not all(math.isfinite(value) for value in xs + ys):
        return _error(
            "invalid_arguments",
            f"series source {source!r} did not yield non-empty finite values",
            argument="series.source",
            source=source,
        )
    return xs, ys, x_labels


def _normalise_series(
    series: list[Any], source_run_dir: str | None, axis_x: Any, axis_y: Any
) -> tuple[list[dict[str, Any]] | None, dict[str, Any] | None]:
    """Resolve each series to numeric arrays and provenance metadata."""
    if not isinstance(series, list) or not series:
        return None, _error("invalid_arguments", "series must be a non-empty list", argument="series")
    result: list[dict[str, Any]] = []
    for index, item in enumerate(series):
        if not isinstance(item, dict):
            return None, _error(
                "invalid_arguments", f"series[{index}] must be an object", argument="series"
            )
        source = item.get("source")
        if not isinstance(source, str) or not source.strip():
            return None, _error(
                "invalid_arguments",
                f"series[{index}].source is required (provenance or data file)",
                argument="series",
            )
        source = source.strip()
        label = item.get("label")
        if not isinstance(label, str) or not label.strip():
            return None, _error(
                "invalid_arguments",
                f"series[{index}].label is required for the legend",
                argument="series",
            )
        kind = item.get("kind", "scatter")
        if kind not in _SUPPORTED_SERIES_KINDS:
            return None, _error(
                "invalid_arguments",
                f"series[{index}].kind must be one of {list(_SUPPORTED_SERIES_KINDS)}",
                argument="series",
            )
        raw_x_col = item.get("x_col", "x")
        raw_y_col = item.get("y_col", "y")
        if not isinstance(raw_x_col, str) or not raw_x_col.strip() or not isinstance(raw_y_col, str) or not raw_y_col.strip():
            return None, _error(
                "invalid_arguments",
                f"series[{index}].x_col and y_col must be non-empty strings",
                argument="series",
            )
        x_col, y_col = raw_x_col.strip(), raw_y_col.strip()
        sort_x = item.get("sort_x", False)
        if not isinstance(sort_x, bool):
            return None, _error(
                "invalid_arguments", f"series[{index}].sort_x must be a boolean", argument="series"
            )
        bins = item.get("bins")
        if bins is not None:
            if isinstance(bins, bool) or not isinstance(bins, int) or bins < 1:
                return None, _error(
                    "invalid_arguments",
                    f"series[{index}].bins must be a positive integer",
                    argument="series",
                )
        annotate = item.get("annotate")
        if annotate is not None and not isinstance(annotate, bool):
            return None, _error(
                "invalid_arguments", f"series[{index}].annotate must be a boolean", argument="series"
            )
        annotate_fmt = item.get("annotate_fmt")
        if annotate_fmt is not None and (not isinstance(annotate_fmt, str) or not annotate_fmt.strip()):
            return None, _error(
                "invalid_arguments", f"series[{index}].annotate_fmt must be a non-empty string", argument="series"
            )

        need_x = kind != "histogram"
        data_file, file_error = _resolve_source_file(source, source_run_dir)
        if file_error is not None:
            return None, file_error
        if data_file is not None:
            if item.get("x") is not None or item.get("y") is not None:
                return None, _error(
                    "invalid_arguments",
                    f"series[{index}] cannot combine a data-file source with inline x/y",
                    argument="series",
                )
            arrays = _read_xy_file(
                data_file, source, x_col=x_col, y_col=y_col, need_x=need_x, allow_categorical_x=(kind == "bar")
            )
        else:
            x_labels_inline: list[str] | None = None
            if need_x:
                raw_inline_x = item.get("x")
                if (
                    kind == "bar"
                    and isinstance(raw_inline_x, (list, tuple))
                    and raw_inline_x
                    and all(isinstance(v, str) and v.strip() for v in raw_inline_x)
                ):
                    x_labels_inline = [v.strip() for v in raw_inline_x]
                    xs_result: list[float] | dict[str, Any] = [float(i) for i in range(len(x_labels_inline))]
                else:
                    xs_result = _numbers(raw_inline_x, f"series[{index}].x")
                if isinstance(xs_result, dict):
                    return None, xs_result
            else:
                xs_result = []
            ys_result = _numbers(item.get("y"), f"series[{index}].y")
            if isinstance(ys_result, dict):
                return None, ys_result
            arrays = (xs_result, ys_result, x_labels_inline)
        if isinstance(arrays, dict):
            return None, arrays
        xs, ys, x_labels = arrays
        if need_x and len(xs) != len(ys):
            return None, _error(
                "invalid_arguments",
                f"series[{index}] x/y lengths differ: {len(xs)} vs {len(ys)}",
                argument="series",
            )
        if len(ys) < 1:
            return None, _error(
                "invalid_arguments",
                f"series[{index}] must contain at least one point",
                argument="series",
            )
        if kind == "spectrum":
            diffs = [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
            if len(xs) < 4 or any(d <= 0.0 for d in diffs) or any(abs(d - diffs[0]) > 1e-4 * diffs[0] for d in diffs):
                return None, _error(
                    "invalid_arguments",
                    f"series[{index}] spectrum requires >= 4 strictly increasing evenly spaced x values",
                    argument="series",
                )

        x_units = item.get("x_units", axis_x)
        y_units = item.get("y_units", axis_y)
        if (need_x or item.get("x_units") is not None) and _canonical_unit(x_units) != _canonical_unit(axis_x):
            return None, _error(
                "incompatible_units",
                f"series[{index}].x_units {x_units!r} is incompatible with axis x units {axis_x!r}",
                argument="series",
            )
        if _canonical_unit(y_units) != _canonical_unit(axis_y):
            return None, _error(
                "incompatible_units",
                f"series[{index}].y_units {y_units!r} is incompatible with axis y units {axis_y!r}",
                argument="series",
            )
        entry: dict[str, Any] = {
            "x": xs,
            "y": ys,
            "source": source,
            "label": label.strip(),
            "kind": kind,
            "x_col": x_col,
            "y_col": y_col,
            "sort_x": sort_x,
            "x_units": axis_x,
            "y_units": axis_y,
        }
        if x_labels is not None:
            entry["x_labels"] = x_labels
        if annotate is not None:
            entry["annotate"] = annotate
        if annotate_fmt is not None:
            entry["annotate_fmt"] = annotate_fmt
        if bins is not None:
            entry["bins"] = bins
        elif kind == "histogram":
            entry["bins"] = 20
        result.append(entry)
    return result, None


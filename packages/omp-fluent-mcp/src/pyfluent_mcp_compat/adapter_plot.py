"""XY plot adapter — render one or more series to files with matplotlib Agg.

The legacy ``x``/``y``/``out_png`` call is preserved verbatim (including its
receipt keys). The new ``series`` call resolves each series' source, legend and
line/scatter semantics, enforces compatible and explicit axis units for
overlaid series, and writes PNG/PDF/SVG files. All numeric work happens in the
child worker; this module only validates, resolves paths and verifies outputs.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

from ._adapter_base import (
    PLOT_INTERPRETER_ENV,
    _child_error,
    resolve_interpreter,
    run_child_module_file,
)
from ._plot_series import (
    PlotSeries,
    _error,
    _normalise_series,
    _numbers,
)
from ._units import canonical_unit as _canonical_unit

_PLOT_TIMEOUT = 120.0
_PLOT_RUNNER_FILE = Path(__file__).resolve().parent / "_workers" / "plot_runner.py"
_SUPPORTED_FORMATS = ("png", "pdf", "svg")


def _output_paths(
    out_png: str | None, formats: list[str] | None
) -> tuple[Path, dict[str, str]] | dict[str, Any]:
    """Resolve the base path and one absolute path per requested format."""
    if not out_png:
        return _error("invalid_arguments", "out_png is required", argument="out_png")
    out_path = Path(out_png).expanduser()
    chosen = list(formats) if formats is not None else ["png"]
    if not chosen or any(fmt not in _SUPPORTED_FORMATS for fmt in chosen):
        return _error(
            "invalid_arguments",
            f"formats must be a non-empty subset of {list(_SUPPORTED_FORMATS)}",
            argument="formats",
        )
    # Preserve order but remove duplicates.
    chosen = list(dict.fromkeys(chosen))
    base = out_path.with_suffix("") if out_path.suffix else out_path
    files = {fmt: str(base.with_name(f"{base.name}.{fmt}").resolve()) for fmt in chosen}
    return base.resolve(), files


def _verify_files(files: dict[str, str]) -> dict[str, Any] | None:
    """Fail closed if a format file is missing, empty or not a real rendering."""
    for fmt, path in files.items():
        file_path = Path(path)
        try:
            size = file_path.stat().st_size
        except OSError:
            return _error(
                "output_missing",
                f"the child reported success but {path} does not exist",
                argument="out_png",
                file=path,
            )
        if size <= 0:
            return _error(
                "output_missing", f"the rendered {fmt} file is empty", file=path, bytes=size
            )
        with file_path.open("rb") as stream:
            head = stream.read(512)
        if fmt == "png" and not head.startswith(b"\x89PNG\r\n\x1a\n"):
            return _error("output_missing", f"{path} is not a PNG", file=path)
        if fmt == "pdf" and not head.startswith(b"%PDF"):
            return _error("output_missing", f"{path} is not a PDF", file=path)
        if fmt == "svg" and (b"<svg" not in head or not any(
            tag in file_path.read_bytes() for tag in (b"<path", b"<line", b"<polyline", b"<g")
        )):
            return _error("output_missing", f"{path} has no SVG graphic elements", file=path)
    return None


async def render_xy_plot_tool(
    backend: Any,
    *,
    x: list[float] | None = None,
    y: list[float] | None = None,
    out_png: str | None = None,
    title: str | None = None,
    xlabel: str | None = None,
    ylabel: str | None = None,
    series: list[PlotSeries] | None = None,
    x_units: str | None = None,
    y_units: str | None = None,
    x_definition: str | None = None,
    y_definition: str | None = None,
    invert_y: bool = False,
    formats: list[str] | None = None,
    source_run_dir: str | None = None,
    journal_preset: str | None = None,
    dpi: int | None = None,
    print_inches: list[float] | None = None,
    publication_mode: bool = False,
    panel_label: str | None = None,
    unit_style: str = "bracket",
    xlim: list[float] | None = None,
    ylim: list[float] | None = None,
    legend_loc: str = "best",
    annotate_bars: bool = False,
    annotate_fmt: str = "{:+.2f}",
) -> dict[str, Any]:
    """Render an XY series (legacy) or multiple series to PNG/PDF/SVG with Agg."""
    del backend
    is_series = series is not None
    if is_series and (x is not None or y is not None):
        return _error(
            "invalid_arguments",
            "series is mutually exclusive with top-level x/y",
            arguments=["series", "x", "y"],
        )
    if not is_series and (x is None or y is None):
        return _error(
            "invalid_arguments", "x and y are required for a legacy single-series call",
            arguments=["x", "y"],
        )
    if not is_series and formats not in (None, ["png"]):
        return _error(
            "invalid_arguments",
            "formats other than ['png'] require the new series call",
            argument="formats",
        )
    if not isinstance(invert_y, bool):
        return _error("invalid_arguments", "invert_y must be a boolean", argument="invert_y")
    if not is_series and invert_y:
        return _error(
            "invalid_arguments", "invert_y requires the new series call", argument="invert_y"
        )

    paths = _output_paths(out_png, formats)
    if isinstance(paths, dict):
        return paths
    base_path, files = paths
    chosen_formats = list(files)

    if is_series:
        all_histogram = bool(series) and all(
            isinstance(item, dict) and item.get("kind") == "histogram" for item in (series or [])
        )
        if len(series or []) > 1 and (
            _canonical_unit(y_units) is None or (not all_histogram and _canonical_unit(x_units) is None)
        ):
            return _error(
                "incompatible_units",
                "overlaid series require explicit x_units and y_units on the axes",
                argument="x_units/y_units",
            )
        normalised, series_error = _normalise_series(series or [], source_run_dir, x_units, y_units)
        if series_error is not None:
            return series_error
        assert normalised is not None
        worker_series = normalised
        axes = {
            "x": {
                "label": xlabel,
                "units": x_units,
                "definition": x_definition,
                "inverted": False,
            },
            "y": {
                "label": ylabel,
                "units": y_units,
                "definition": y_definition,
                "inverted": bool(invert_y),
            },
        }
        primary = files.get("png", files[chosen_formats[0]])
        params: dict[str, Any] = {
            "mode": "series",
            "out_png": primary,
            "title": title,
            "series": worker_series,
            "axes": axes,
            "files": files,
            "invert_y": bool(invert_y),
        }
    else:
        xs_result = _numbers(x, "x")
        if isinstance(xs_result, dict):
            return xs_result
        ys_result = _numbers(y, "y")
        if isinstance(ys_result, dict):
            return ys_result
        if len(xs_result) != len(ys_result):
            return _error(
                "invalid_arguments",
                f"x and y differ in length: {len(xs_result)} vs {len(ys_result)}",
                arguments=["x", "y"],
            )
        if len(xs_result) < 2:
            return _error(
                "invalid_arguments",
                "at least two points are required to render a line plot",
                arguments=["x", "y"],
            )
        if Path(out_png or "").expanduser().suffix.lower() != ".png":
            return _error(
                "invalid_arguments",
                f"out_png must be a .png path: {out_png}",
                argument="out_png",
            )
        primary = files["png"]
        params = {
            "mode": "legacy",
            "x": xs_result,
            "y": ys_result,
            "out_png": primary,
            "title": title,
            "xlabel": xlabel,
            "ylabel": ylabel,
        }

    if journal_preset is not None:
        params["journal_preset"] = journal_preset
    if dpi is not None:
        params["dpi"] = dpi
    if print_inches is not None:
        params["print_inches"] = print_inches
    if publication_mode:
        params["publication_mode"] = True
    if panel_label is not None:
        params["panel_label"] = panel_label
    if unit_style != "bracket":
        params["unit_style"] = unit_style
    for bound_name, bound_val in (("xlim", xlim), ("ylim", ylim)):
        if bound_val is not None:
            parsed = _numbers(bound_val, bound_name)
            if isinstance(parsed, dict):
                return parsed
            if len(parsed) != 2 or parsed[0] >= parsed[1]:
                return _error(
                    "invalid_arguments",
                    f"{bound_name} must be [min, max] with min < max",
                    argument=bound_name,
                )
            params[bound_name] = parsed
    if not isinstance(legend_loc, str) or not legend_loc.strip():
        return _error("invalid_arguments", "legend_loc must be a non-empty string", argument="legend_loc")
    if legend_loc.strip() != "best":
        params["legend_loc"] = legend_loc.strip()
    if not isinstance(annotate_bars, bool):
        return _error("invalid_arguments", "annotate_bars must be a boolean", argument="annotate_bars")
    if annotate_bars:
        params["annotate_bars"] = True
    if not isinstance(annotate_fmt, str) or not annotate_fmt.strip():
        return _error("invalid_arguments", "annotate_fmt must be a non-empty string", argument="annotate_fmt")
    if annotate_fmt != "{:+.2f}":
        params["annotate_fmt"] = annotate_fmt

    interpreter_path, error = resolve_interpreter(
        PLOT_INTERPRETER_ENV, default=sys.executable
    )
    if error is not None:
        return error
    try:
        base_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _error(
            "invalid_arguments",
            f"cannot create the output directory for {base_path}: {exc}",
            argument="out_png",
        )

    payload, child_error, interpreter = await asyncio.to_thread(
        run_child_module_file,
        interpreter_env=PLOT_INTERPRETER_ENV,
        worker_file=_PLOT_RUNNER_FILE,
        params=params,
        timeout=_PLOT_TIMEOUT,
        interpreter_default=sys.executable,
        interpreter=interpreter_path,
    )
    if child_error is not None:
        return child_error
    assert payload is not None
    if payload.get("error"):
        return _child_error(payload, interpreter)

    file_error = _verify_files(files)
    if file_error is not None:
        return file_error

    png_path = files.get("png")
    png_size = Path(png_path).stat().st_size if png_path else None
    width = int(payload.get("width") or 0) or None
    height = int(payload.get("height") or 0) or None
    if png_path and (png_size <= 0 or width is None or height is None):
        return _error(
            "output_missing",
            "the rendered PNG is empty",
            interpreter=interpreter,
            out_png=png_path,
            bytes=png_size,
            child_payload=payload,
        )

    result: dict[str, Any] = {
        "status": "ok",
        "tool": "render_xy_plot",
        "mode": "series" if is_series else "legacy",
        "provenance": (
            "host-side child process with matplotlib Agg; PyFluent-Visualization "
            "is not installed in this environment, so XY plots are "
            "rendered directly"
        ),
        "interpreter": interpreter,
        "matplotlib_version": payload.get("matplotlib_version"),
        "backend": payload.get("backend"),
        "out_png": png_path or primary,
        "bytes": png_size,
        "width": width,
        "height": height,
        "dpi": payload.get("dpi"),
        "journal_preset": payload.get("journal_preset"),
        "print_inches": payload.get("print_inches"),
        "effective_dpi_x": payload.get("effective_dpi_x"),
        "effective_dpi_y": payload.get("effective_dpi_y"),
        "publication_mode": payload.get("publication_mode"),
        "panel_label": payload.get("panel_label"),
        "unit_style": payload.get("unit_style"),
        "suppressed_title": payload.get("suppressed_title"),
        "point_count": payload.get("point_count"),
        "non_blank_fraction": payload.get("non_blank_fraction"),
        "ink_pixels": payload.get("ink_pixels"),
        "x_limits": payload.get("x_limits"),
        "y_limits": payload.get("y_limits"),
        "x_data_limits": payload.get("x_data_limits"),
        "y_data_limits": payload.get("y_data_limits"),
        "warnings": payload.get("warnings", []),
    }
    if is_series:
        result["axes"] = payload.get("axes", axes)
        result["series"] = payload.get("series", [])
        result["files"] = payload.get(
            "files", {fmt: {"path": path, "bytes": Path(path).stat().st_size} for fmt, path in files.items()}
        )
        result["formats"] = chosen_formats
        result["invert_y"] = bool(invert_y)
    return result

"""Standalone child-process runner for XY plotting with matplotlib Agg.

Two request shapes are read from stdin:

* legacy: ``{"x": [...], "y": [...], "out_png": "...", ...}`` — one line series.
* series: ``{"mode": "series", "series": [...], "axes": {...}, "files": {...}, ...}``
  where every series carries resolved numeric ``x``/``y`` arrays plus its
  provenance (``source``), legend ``label`` and ``kind`` (``line``/``scatter``).

The adapter resolves source files, units and output paths before dispatch. This
worker still rejects malformed payloads so a hand-invoked child cannot emit a
misleading receipt. It never reads caller files itself: every array it plots is
already present in the JSON request.
"""
from __future__ import annotations

import json
import math
import sys
import traceback
from pathlib import Path
from typing import Any

try:
    from ._protocol import MARKER, run_worker_main
except ImportError:
    from _protocol import MARKER, run_worker_main

SUPPORTED_FORMATS = ("png", "pdf", "svg")
SUPPORTED_SERIES_KINDS = ("line", "scatter", "bar", "histogram", "spectrum")
JOURNAL_PRESETS: dict[str, dict[str, Any]] = {
    "elsevier-1col": {"print_inches": [3.54, 2.65], "dpi": 600},
    "elsevier-1.5col": {"print_inches": [5.51, 3.67], "dpi": 600},
    "elsevier-2col": {"print_inches": [7.48, 4.50], "dpi": 600},
}


def _resolve_layout(params: dict[str, Any]) -> tuple[list[float], int, str | None]:
    """Resolve (print_inches, dpi, journal_preset) preserving legacy defaults."""
    preset = params.get("journal_preset")
    if preset is not None:
        if not isinstance(preset, str) or preset not in JOURNAL_PRESETS:
            raise ValueError(
                f"unknown journal_preset: {preset!r}; expected one of {sorted(JOURNAL_PRESETS)}"
            )
        print_inches = [float(v) for v in JOURNAL_PRESETS[preset]["print_inches"]]
        dpi = int(JOURNAL_PRESETS[preset]["dpi"])
    else:
        print_inches = [6.0, 4.0]
        dpi = 120

    raw_size = params.get("print_inches")
    if raw_size is not None:
        size = _finite_numbers(raw_size, "print_inches")
        if len(size) != 2 or size[0] <= 0.0 or size[1] <= 0.0:
            raise ValueError("print_inches must be a 2-element list of positive numbers")
        print_inches = size

    raw_dpi = params.get("dpi")
    if raw_dpi is not None:
        try:
            dpi = int(raw_dpi)
        except (TypeError, ValueError) as exc:
            raise ValueError("dpi must be a positive integer") from exc
        if dpi <= 0:
            raise ValueError("dpi must be a positive integer")

    return print_inches, dpi, preset


def _finite_numbers(values: Any, name: str) -> list[float]:
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{name} must be a list of numbers")
    result = [float(value) for value in values]
    if not all(math.isfinite(value) for value in result):
        raise ValueError(f"{name} must contain only finite values")
    return result


def _normalise_series(params: dict[str, Any]) -> list[dict[str, Any]]:
    """Return validated series records with numeric arrays (no file access)."""
    raw = params.get("series")
    if not isinstance(raw, list) or not raw:
        raise ValueError("series must be a non-empty list")
    normalised: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"series[{index}] must be an object")
        kind = item.get("kind", "scatter")
        if kind not in SUPPORTED_SERIES_KINDS:
            raise ValueError(f"series[{index}].kind must be one of {list(SUPPORTED_SERIES_KINDS)}")
        ys = _finite_numbers(item.get("y"), f"series[{index}].y")
        if len(ys) < 1:
            raise ValueError(f"series[{index}] must contain at least one point")
        if kind == "histogram":
            xs = []
        else:
            xs = _finite_numbers(item.get("x"), f"series[{index}].x")
            if len(xs) != len(ys):
                raise ValueError(
                    f"series[{index}] lengths differ: x={len(xs)} y={len(ys)}"
                )
        if kind == "spectrum":
            diffs = [xs[i + 1] - xs[i] for i in range(len(xs) - 1)]
            if len(xs) < 4 or any(d <= 0.0 for d in diffs) or any(abs(d - diffs[0]) > 1e-4 * diffs[0] for d in diffs):
                raise ValueError(
                    f"series[{index}] spectrum requires >= 4 strictly increasing evenly spaced x values"
                )
        raw_bins = item.get("bins", 20)
        if isinstance(raw_bins, bool) or not isinstance(raw_bins, int) or raw_bins < 1:
            raise ValueError(f"series[{index}].bins must be a positive integer")
        raw_x_labels = item.get("x_labels")
        x_labels: list[str] | None = None
        if raw_x_labels is not None:
            if not isinstance(raw_x_labels, list) or len(raw_x_labels) != len(ys):
                raise ValueError(f"series[{index}].x_labels must match y length")
            x_labels = [str(lbl) for lbl in raw_x_labels]
        rec_norm: dict[str, Any] = {
            "kind": kind,
            "x": xs,
            "y": ys,
            "x_col": str(item.get("x_col") or "x"),
            "y_col": str(item.get("y_col") or "y"),
            "sort_x": bool(item.get("sort_x", False)),
            "bins": raw_bins,
            "label": item.get("label"),
            "source": item.get("source"),
            "x_units": item.get("x_units"),
            "y_units": item.get("y_units"),
        }
        if x_labels is not None:
            rec_norm["x_labels"] = x_labels
        if item.get("annotate") is not None:
            rec_norm["annotate"] = bool(item["annotate"])
        if item.get("annotate_fmt") is not None:
            rec_norm["annotate_fmt"] = str(item["annotate_fmt"])
        normalised.append(rec_norm)
    return normalised


def _normalise_axes(params: dict[str, Any]) -> dict[str, dict[str, Any]]:
    raw = params.get("axes") or {}
    if not isinstance(raw, dict):
        raise ValueError("axes must be an object")
    axes: dict[str, dict[str, Any]] = {}
    for name in ("x", "y"):
        entry = raw.get(name) or {}
        if not isinstance(entry, dict):
            raise ValueError(f"axes.{name} must be an object")
        axes[name] = {
            "label": entry.get("label"),
            "units": entry.get("units"),
            "definition": entry.get("definition"),
            "inverted": bool(entry.get("inverted", False)),
        }
    return axes


def _normalise_files(params: dict[str, Any]) -> dict[str, str]:
    raw = params.get("files") or {}
    if not isinstance(raw, dict) or not raw:
        raise ValueError("files must map a format to an output path")
    files: dict[str, str] = {}
    for fmt, path in raw.items():
        if fmt not in SUPPORTED_FORMATS:
            raise ValueError(f"unsupported output format: {fmt}")
        files[fmt] = str(path)
    return files


def run_plot_job(params: dict[str, Any]) -> dict[str, Any]:
    """Render one or more XY series with matplotlib Agg and return a receipt payload."""
    mode = str(params.get("mode") or "legacy")
    payload: dict[str, Any] = {
        "tool": "render_xy_plot",
        "mode": mode,
        "out_png": params.get("out_png"),
        "warnings": [],
    }
    try:
        if mode == "legacy":
            series = [
                {
                    "kind": "line",
                    "x": _finite_numbers(params.get("x"), "x"),
                    "y": _finite_numbers(params.get("y"), "y"),
                    "label": None,
                    "source": "inline:x,y",
                    "x_units": None,
                    "y_units": None,
                }
            ]
            if len(series[0]["x"]) != len(series[0]["y"]):
                raise ValueError("x and y differ in length")
            if len(series[0]["x"]) < 2:
                raise ValueError("at least two points are required")
            axes = {
                "x": {
                    "label": params.get("xlabel"),
                    "units": None,
                    "definition": None,
                    "inverted": False,
                },
                "y": {
                    "label": params.get("ylabel"),
                    "units": None,
                    "definition": None,
                    "inverted": False,
                },
            }
            files = {"png": str(params["out_png"])}
        elif mode == "series":
            series = _normalise_series(params)
            axes = _normalise_axes(params)
            files = _normalise_files(params)
        else:
            raise ValueError(f"unknown plot mode: {mode}")

        print_inches, dpi, journal_preset = _resolve_layout(params)

        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        import numpy as np
        from matplotlib import image as matplotlib_image

        publication_mode = bool(params.get("publication_mode", False))
        panel_label = params.get("panel_label")
        unit_style = str(params.get("unit_style", "bracket"))
        if unit_style not in ("bracket", "paren"):
            raise ValueError("unit_style must be 'bracket' or 'paren'")

        if journal_preset is not None or publication_mode:
            plt.rcParams.update(
                {
                    "font.family": "sans-serif",
                    "font.sans-serif": ["Arial", "Helvetica", "DejaVu Sans"],
                    "pdf.fonttype": 42,
                    "ps.fonttype": 42,
                    "axes.labelsize": 8.0,
                    "xtick.labelsize": 7.0,
                    "ytick.labelsize": 7.0,
                    "legend.fontsize": 7.0,
                    "axes.titlesize": 8.5,
                }
            )

        payload["matplotlib_version"] = matplotlib.__version__
        payload["backend"] = matplotlib.get_backend()
        payload["journal_preset"] = journal_preset
        payload["print_inches"] = print_inches
        payload["publication_mode"] = publication_mode
        payload["panel_label"] = panel_label
        payload["unit_style"] = unit_style
        payload["suppressed_title"] = params.get("title") if publication_mode else None

        figure, plot_axes = plt.subplots(
            figsize=(print_inches[0], print_inches[1]),
            dpi=dpi,
        )
        pub_styles = [("-", "o"), ("--", "s"), ("-.", "^"), (":", "D"), ((0, (3, 1, 1, 1)), "v")]
        try:
            all_x: list[float] = []
            all_y: list[float] = []
            spectrum_meta: dict[int, dict[str, float]] = {}
            hist_items = [item for item in series if item["kind"] == "histogram"]
            unified_bins = (
                np.histogram_bin_edges(
                    np.concatenate([np.asarray(item["y"], dtype=float) for item in hist_items]),
                    bins=int(hist_items[0].get("bins") or 20),
                )
                if len(hist_items) >= 2
                else None
            )
            bar_labels: list[str] | None = None
            bar_xs: list[float] | None = None
            drew_zero_line = False
            for index, item in enumerate(series):
                xs, ys = item["x"], item["y"]
                all_x.extend(xs)
                all_y.extend(ys)
                colour = f"C{index % 10}"
                linestyle, marker = pub_styles[index % len(pub_styles)] if publication_mode else ("-", "o")
                kind = item["kind"]
                if kind == "line":
                    plot_xs, plot_ys = xs, ys
                    if item.get("sort_x"):
                        order = sorted(range(len(xs)), key=xs.__getitem__)
                        plot_xs = [xs[i] for i in order]
                        plot_ys = [ys[i] for i in order]
                    plot_axes.plot(
                        plot_xs,
                        plot_ys,
                        color=colour,
                        linestyle=linestyle,
                        linewidth=1.4,
                        marker=marker,
                        markersize=3.0,
                        label=item["label"],
                    )
                    if len(plot_xs) > 1 and len(set(plot_xs)) != len(plot_xs):
                        payload["warnings"].append(
                            {
                                "code": "line_series_repeated_x",
                                "series": index,
                                "message": (
                                    "line series has repeated x values; a connecting "
                                    "line implies a known contour order"
                                ),
                            }
                        )
                elif kind == "bar":
                    if not drew_zero_line and min(ys) < 0.0 < max(ys):
                        plot_axes.axhline(0.0, color="#333333", linewidth=0.8, zorder=1)
                        drew_zero_line = True
                    rects = plot_axes.bar(
                        xs,
                        ys,
                        width=0.58 if item.get("x_labels") else 0.72,
                        color=colour,
                        alpha=0.85,
                        edgecolor="#222222",
                        linewidth=0.6,
                        label=item["label"],
                        zorder=3,
                    )
                    if item.get("x_labels") is not None:
                        bar_xs = xs
                        bar_labels = item["x_labels"]
                    if item.get("annotate", params.get("annotate_bars", False)):
                        fmt = str(item.get("annotate_fmt") or params.get("annotate_fmt") or "{:+.2f}")
                        span = max(max(ys) - min(ys), 1e-9)
                        pad = 0.03 * span
                        for rect, val in zip(rects, ys):
                            y_pos = float(val) + pad if val >= 0 else float(val) - pad
                            va = "bottom" if val >= 0 else "top"
                            plot_axes.text(
                                rect.get_x() + rect.get_width() / 2.0,
                                y_pos,
                                fmt.format(float(val)),
                                ha="center",
                                va=va,
                                fontsize=6.8,
                                color="#111111",
                            )
                elif kind == "histogram":
                    if unified_bins is not None:
                        plot_axes.hist(
                            ys,
                            bins=unified_bins,
                            histtype="stepfilled",
                            color=colour,
                            alpha=0.18,
                            label=item["label"],
                        )
                        plot_axes.hist(
                            ys,
                            bins=unified_bins,
                            histtype="step",
                            color=colour,
                            linewidth=1.5,
                        )
                    else:
                        plot_axes.hist(
                            ys,
                            bins=int(item.get("bins") or 20),
                            color=colour,
                            alpha=0.72,
                            edgecolor="white",
                            linewidth=0.5,
                            label=item["label"],
                        )
                elif kind == "spectrum":
                    arr_x = np.asarray(xs, dtype=float)
                    arr_y = np.asarray(ys, dtype=float)
                    diffs = np.diff(arr_x)
                    n = len(arr_y)
                    freq = np.fft.rfftfreq(n, d=float(diffs[0]))[1:]
                    amp = (np.abs(np.fft.rfft(arr_y - float(arr_y.mean()))) * 2.0 / n)[1:]
                    plot_axes.plot(
                        freq,
                        amp,
                        color=colour,
                        linestyle=linestyle,
                        linewidth=1.4,
                        label=item["label"],
                    )
                    if len(amp):
                        peak_idx = int(np.argmax(amp))
                        spectrum_meta[index] = {
                            "dominant_frequency": float(freq[peak_idx]),
                            "dominant_amplitude": float(amp[peak_idx]),
                        }
                else:
                    plot_axes.scatter(
                        xs,
                        ys,
                        color=colour,
                        marker=marker if publication_mode else "o",
                        s=18.0,
                        label=item["label"],
                    )
            plot_axes.grid(True, linewidth=0.4, alpha=0.5)
            if publication_mode:
                if panel_label:
                    plot_axes.set_title(str(panel_label), loc="left", fontweight="bold", pad=4)
            elif params.get("title"):
                plot_axes.set_title(params["title"])
            for name, setter in (("x", plot_axes.set_xlabel), ("y", plot_axes.set_ylabel)):
                spec = axes[name]
                if spec["label"] or spec["units"]:
                    label = spec["label"] or name
                    if spec["units"]:
                        setter(f"{label} [{spec['units']}]" if unit_style == "bracket" else f"{label} ({spec['units']})")
                    else:
                        setter(label)
            if axes["y"]["inverted"]:
                plot_axes.invert_yaxis()
            if bar_labels is not None and bar_xs is not None:
                plot_axes.set_xticks(bar_xs)
                plot_axes.set_xticklabels(bar_labels, rotation=18, ha="right")
            if params.get("xlim") is not None:
                plot_axes.set_xlim(*params["xlim"])
            if params.get("ylim") is not None:
                plot_axes.set_ylim(*params["ylim"])
            if any(item["label"] for item in series):
                plot_axes.legend(
                    loc=str(params.get("legend_loc") or "best"),
                    frameon=True,
                    framealpha=0.88,
                )
            figure.tight_layout()

            for fmt, path in files.items():
                figure.savefig(path, format=fmt, dpi=dpi)

            payload["x_limits"] = [float(value) for value in plot_axes.get_xlim()]
            payload["y_limits"] = [float(value) for value in plot_axes.get_ylim()]
            payload["x_data_limits"] = [min(all_x), max(all_x)] if all_x else None
            payload["y_data_limits"] = [min(all_y), max(all_y)]
            payload["point_count"] = sum(len(item["y"]) for item in series)
            payload["axes"] = axes
            series_receipts = []
            for index, item in enumerate(series):
                rec: dict[str, Any] = {
                    "source": item["source"],
                    "label": item["label"],
                    "kind": item["kind"],
                    "point_count": len(item["y"]),
                    "x_col": item.get("x_col", "x"),
                    "y_col": item.get("y_col", "y"),
                    "x_units": item["x_units"],
                    "y_units": item["y_units"],
                    "x_data_limits": [min(item["x"]), max(item["x"])] if item["x"] else None,
                    "y_data_limits": [min(item["y"]), max(item["y"])],
                }
                if item.get("x_labels") is not None:
                    rec["x_labels"] = item["x_labels"]
                if index in spectrum_meta:
                    rec.update(spectrum_meta[index])
                series_receipts.append(rec)
            payload["series"] = series_receipts
        finally:
            plt.close(figure)

        file_receipts: dict[str, dict[str, Any]] = {}
        for fmt, path in files.items():
            file_path = Path(path)
            file_receipts[fmt] = {
                "path": str(file_path),
                "bytes": int(file_path.stat().st_size),
            }
        payload["files"] = file_receipts
        payload["bytes"] = file_receipts.get("png", {}).get("bytes")

        png_path = files.get("png")
        if png_path:
            image = np.asarray(matplotlib_image.imread(png_path))
            height = int(image.shape[0])
            width = int(image.shape[1])
            rgb = image[..., :3] if image.ndim == 3 else image.reshape(height, width, 1)
            ink = (rgb < 0.985).any(axis=-1)
            payload.update(
                {
                    "width": width,
                    "height": height,
                    "dpi": dpi,
                    "effective_dpi_x": round(width / print_inches[0], 1),
                    "effective_dpi_y": round(height / print_inches[1], 1),
                    "ink_pixels": int(ink.sum()),
                    "non_blank_fraction": float(ink.mean()),
                }
            )
        else:
            # A receipt without a raster export must say so rather than invent metrics.
            payload.update(
                {
                    "width": None,
                    "height": None,
                    "dpi": dpi,
                    "effective_dpi_x": None,
                    "effective_dpi_y": None,
                    "ink_pixels": None,
                    "non_blank_fraction": None,
                }
            )
    except Exception:  # noqa: BLE001 - child protocol returns error payload behind marker
        payload["error"] = {
            "code": "plot_failed",
            "message": traceback.format_exc().strip().splitlines()[-1],
            "traceback": traceback.format_exc(),
            "error_class": "internal",
            "recovery": {"kind": "retry", "retryable": True},
        }
    return payload


def main() -> int:
    return run_worker_main(
        run_plot_job,
        error_code="plot_failed",
        error_class="internal",
        recovery_kind="retry",
        extra_error_fields={"tool": "render_xy_plot", "mode": "legacy"},
    )


if __name__ == "__main__":
    raise SystemExit(main())

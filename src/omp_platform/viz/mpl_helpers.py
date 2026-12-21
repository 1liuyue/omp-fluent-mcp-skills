"""Universal matplotlib helpers enforcing FIGURE_PRESETS, nice colorbar ticks, and full bbox collection."""
from __future__ import annotations

import math
from typing import Any

import numpy as np

from .templates import FIGURE_PRESETS


def apply_preset(preset_name: str = "thesis-cn") -> dict[str, Any]:
    """Apply a named preset from `FIGURE_PRESETS` to `matplotlib.rcParams` and return the preset spec."""
    import matplotlib as mpl  # type: ignore[import-not-found]

    if preset_name not in FIGURE_PRESETS:
        raise KeyError(f"Unknown figure preset: {preset_name!r}")
    spec = FIGURE_PRESETS[preset_name]
    font_list: list[str] = []
    if spec.get("font_zh"):
        font_list.append(str(spec["font_zh"]))
    if spec.get("font_en"):
        font_list.append(str(spec["font_en"]))
    font_list.append("DejaVu Sans")
    pt = float(spec["font_size_pt"])
    td = str(spec["tick_direction"])
    mpl.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": font_list,
            "mathtext.fontset": "stix" if spec.get("font_en") == "Times New Roman" else "dejavusans",
            "font.size": pt,
            "axes.titlesize": pt + 0.5,
            "axes.labelsize": pt,
            "xtick.labelsize": max(pt - 0.8, 6.0),
            "ytick.labelsize": max(pt - 0.8, 6.0),
            "legend.fontsize": max(pt - 1.0, 6.0),
            "xtick.direction": td,
            "ytick.direction": td,
            "axes.unicode_minus": False,
            "savefig.dpi": int(spec["dpi"]),
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )
    return dict(spec)


def nice_colorbar_bounds(
    vmin: float,
    vmax: float,
    target_intervals: int = 5,
    *,
    symmetric: bool = False,
) -> tuple[float, float, np.ndarray, list[str]]:
    """Compute evenly spaced, round colorbar ticks that strictly enclose `[vmin, vmax]` (zero clipping).

    Returns `(cb_min, cb_max, ticks, tick_labels)` with uniform decimal formatting.
    """
    lo_in, hi_in = float(vmin), float(vmax)
    if not (math.isfinite(lo_in) and math.isfinite(hi_in)):
        raise ValueError(f"Non-finite colorbar extrema: [{lo_in}, {hi_in}]")
    if lo_in > hi_in:
        raise ValueError(f"Inverted colorbar extrema: [{lo_in}, {hi_in}]")

    n_int = max(int(target_intervals), 1)
    if symmetric:
        amax = max(abs(lo_in), abs(hi_in), 1e-12)
        raw = amax / max(n_int // 2, 1)
    else:
        raw = max(hi_in - lo_in, 1e-12) / n_int

    exp = math.floor(math.log10(raw))
    base = raw / (10.0**exp)
    step = 10.0 * (10.0**exp)
    for mult in (1.0, 2.0, 2.5, 4.0, 5.0, 10.0):
        if base <= mult + 1e-12:
            step = mult * (10.0**exp)
            break

    if symmetric:
        n_half = max(int(math.ceil(max(abs(lo_in), abs(hi_in), 1e-12) / step)), 1)
        lo, hi = -n_half * step, n_half * step
        n_ticks = 2 * n_half + 1
    else:
        lo = math.floor(lo_in / step) * step
        hi = math.ceil(hi_in / step) * step
        n_ticks = max(int(round((hi - lo) / step)) + 1, 2)

    ticks = np.linspace(lo, hi, n_ticks)
    if step >= 1.0 and abs(step - round(step)) < 1e-9:
        dec = 0
    elif step >= 0.1 and abs(step * 10 - round(step * 10)) < 1e-9:
        dec = 1
    elif step >= 0.01 and abs(step * 100 - round(step * 100)) < 1e-9:
        dec = 2
    else:
        dec = max(0, -math.floor(math.log10(step)) + 1)

    labels = [f"{(0.0 if abs(float(v)) < 1e-12 else float(v)):.{dec}f}" for v in ticks]
    return float(lo), float(hi), ticks, labels


def collect_text_bboxes(
    fig: Any,
    *,
    include_texts: bool = True,
    include_legends: bool = True,
) -> tuple[list[dict[str, Any]], tuple[float, float]]:
    """Collect display-pixel bounding boxes for suptitle, axis titles/labels, texts, and legends."""
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    cw, ch = fig.canvas.get_width_height()
    candidates: list[tuple[str, Any]] = []

    if getattr(fig, "_suptitle", None) is not None and fig._suptitle.get_text().strip():
        candidates.append(("suptitle", fig._suptitle))
    if include_legends:
        for li, leg in enumerate(getattr(fig, "legends", ())):
            candidates.append((f"fig_legend_{li}", leg))
    for i, ax in enumerate(fig.axes):
        if ax.title.get_text().strip():
            candidates.append((f"ax{i}_title", ax.title))
        if ax.xaxis.label.get_text().strip():
            candidates.append((f"ax{i}_xlabel", ax.xaxis.label))
        if ax.yaxis.label.get_text().strip():
            candidates.append((f"ax{i}_ylabel", ax.yaxis.label))
        if include_texts:
            for ti, txt in enumerate(ax.texts):
                if txt.get_text().strip():
                    candidates.append((f"ax{i}_text_{ti}", txt))
        if include_legends:
            leg = ax.get_legend()
            if leg is not None:
                candidates.append((f"ax{i}_legend", leg))

    boxes: list[dict[str, Any]] = []
    for lbl, artist in candidates:
        bb = artist.get_window_extent(renderer=renderer)
        if bb.width > 0 and bb.height > 0:
            boxes.append(
                {
                    "label": lbl,
                    "x0": float(bb.x0),
                    "y0": float(bb.y0),
                    "x1": float(bb.x1),
                    "y1": float(bb.y1),
                }
            )
    return boxes, (float(cw), float(ch))

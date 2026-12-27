"""Universal matplotlib helpers enforcing FIGURE_PRESETS, nice colorbar ticks, and full bbox collection."""
from __future__ import annotations

import math
import threading
import warnings
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

import numpy as np

from .templates import FIGURE_PRESETS


_STYLE_LOCK = threading.RLock()


def apply_preset(preset_name: str = "thesis-cn", *, spec=None) -> dict[str, Any]:
    """Apply print settings and report the font families available to this renderer."""
    import matplotlib as mpl
    from matplotlib import font_manager

    spec = dict(FIGURE_PRESETS[preset_name] if spec is None else spec)
    available = {f.name for f in font_manager.fontManager.ttflist}
    serif = spec["font_en"] == "Times New Roman"
    latin = next(f for f in (spec["font_en"], "DejaVu Serif" if serif else "DejaVu Sans") if f in available)
    chinese = next((f for f in (spec["font_zh"], "Noto Sans CJK SC", "Microsoft YaHei", "SimHei")
                    if f in available), None)
    families = list(dict.fromkeys([latin] + ([chinese] if chinese else []) + ["DejaVu Sans"]))
    pt = float(spec["font_size_pt"])
    mpl.rcParams.update({
        "font.family": families,
        "font.size": pt,
        "mathtext.fontset": "stix" if serif else "dejavusans",
        "axes.unicode_minus": True,
        "axes.titlesize": pt,
        "axes.titlepad": 5,
        "axes.labelsize": pt,
        "axes.linewidth": 0.65,
        "axes.labelpad": 3,
        "axes.formatter.useoffset": False,
        "axes.edgecolor": "#24292e",
        "lines.linewidth": 1.1,
        "lines.markersize": 4,
        "legend.fontsize": pt,
        "legend.frameon": False,
        "grid.linewidth": 0.5,
        "grid.color": "#c7cdd2",
        "figure.facecolor": "white",
        "axes.facecolor": "white",
        "savefig.facecolor": "white",
        "savefig.bbox": None,
        "savefig.dpi": int(spec["dpi"]),
        "pdf.fonttype": 42,
        "pdf.use14corefonts": False,
        "ps.fonttype": 42,
        "svg.fonttype": "none",
        "text.usetex": False,
    })
    for axis in ("xtick", "ytick"):
        mpl.rcParams.update({f"{axis}.labelsize": pt, f"{axis}.direction": spec["tick_direction"],
                             f"{axis}.major.size": 3, f"{axis}.major.width": 0.65, f"{axis}.major.pad": 3})
    spec.update(resolved_fonts=families, font_substitutions={
        requested: actual for requested, actual in ((spec["font_en"], latin), (spec["font_zh"], chinese))
        if requested and requested != actual
    }, axis_width_pt=0.65, line_width_pt=1.1)
    return spec


@contextmanager
def print_style(preset: str, spec=None):
    """Keep Matplotlib's process-wide style local to the complete draw and export."""
    import matplotlib as mpl

    with _STYLE_LOCK, mpl.rc_context(), warnings.catch_warnings():
        warnings.filterwarnings("error", message="Glyph .* missing from .*font")
        warnings.filterwarnings("error", message="constrained_layout not applied.*")
        try:
            yield apply_preset(preset, spec=spec)
        except UserWarning as exc:
            raise ValueError(f"Print preflight failed: {exc}") from exc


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

    if lo_in == hi_in and not symmetric:
        pad = abs(lo_in) * 0.05 or 0.5
        lo_in, hi_in = lo_in - pad, hi_in + pad

    n_int = max(int(target_intervals), 1)
    if symmetric:
        amax = max(abs(lo_in), abs(hi_in), 1e-12)
        raw = amax / max(n_int // 2, 1)
    else:
        raw = (hi_in - lo_in) / n_int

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
    ticks[np.abs(ticks) < step * 1e-10] = 0.
    dec = max(0, -Decimal(f"{step:.10g}").normalize().as_tuple().exponent)
    labels = [f"{float(v):.{dec}f}" for v in ticks]
    if max(map(len, labels)) > 8:
        significant = max(1, math.ceil(math.log10(max(abs(lo), abs(hi)) / step)) + 1)
        labels = [f"{float(v):.{significant}e}" for v in ticks]
    labels = [label.replace("-", "−") for label in labels]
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

    for i, txt in enumerate(fig.texts):
        if txt.get_text().strip():
            candidates.append((f"fig_text_{i}", txt))
    if include_legends:
        for li, leg in enumerate(getattr(fig, "legends", ())):
            candidates.append((f"fig_legend_{li}", leg))
    for i, ax in enumerate(fig.axes):
        for loc, title in (("center", ax.title), ("left", ax._left_title), ("right", ax._right_title)):
            if title.get_text().strip():
                candidates.append((f"ax{i}_title_{loc}", title))
        if ax.axison and ax.xaxis.get_visible() and ax.xaxis.label.get_text().strip():
            candidates.append((f"ax{i}_xlabel", ax.xaxis.label))
        if ax.axison and ax.yaxis.get_visible() and ax.yaxis.label.get_text().strip():
            candidates.append((f"ax{i}_ylabel", ax.yaxis.label))
        if ax.axison:
            for axis in (ax.xaxis, ax.yaxis):
                if not axis.get_visible():
                    continue
                prefix = f"ax{i}_{axis.axis_name}"
                offset = axis.get_offset_text()
                if offset.get_text().strip():
                    candidates.append((prefix + "_offset", offset))
                low, high = sorted(axis.get_view_interval())
                eps = (high - low) * 1e-10
                for j, tick in enumerate(axis.get_major_ticks() + axis.get_minor_ticks()):
                    if not tick.get_visible() or not low - eps <= tick.get_loc() <= high + eps:
                        continue
                    for side, txt in enumerate((tick.label1, tick.label2)):
                        if txt.get_visible() and txt.get_text().strip():
                            candidates.append((f"{prefix}_tick_{j}_{side}", txt))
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
        if not artist.get_visible():
            continue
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

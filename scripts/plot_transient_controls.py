"""Recompute paired port effects and render one submission figure per comparison set."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

if __package__:
    from .plot_network_study import finish_figure, setup_plot
else:
    from plot_network_study import finish_figure, setup_plot


_PAIRS = {
    "cores": ("baseline", "trial"),
    "residuals": ("baseline", "trial"),
    "sampling_short": ("common", "dense_short"),
    "sampling_long": ("sparse_long", "dense_long"),
    "duration_sparse": ("common", "sparse_long"),
    "duration_dense": ("dense_short", "dense_long"),
}


def _number(v):
    if type(v) not in (float, int) or not math.isfinite(v):
        raise ValueError("invalid_plot_value")
    return v


def effects(report, key):
    factor = key if key in ("cores", "residuals") else "window"
    if report["scope"] != "paired_port_sensitivity" or report["factor"] != factor:
        raise ValueError("wrong_control_factor")
    left, right = (report["windows"][w]["metrics"] for w in _PAIRS[key])
    comparison = report["comparisons"][key]
    tol = _number(report["relative_tolerance"])
    if (not 0 < tol < 1 or not left or left.keys() != right.keys()
            or left.keys() != comparison["differences"].keys()):
        raise ValueError("incomplete_plot_evidence")
    result = []
    for metric, change in (("mean", "mean"), ("rms", "rms_relative")):
        values = {}
        for name, entry in left.items():
            a, b = _number(entry[metric]), _number(right[name][metric])
            if metric == "rms" and (min(a, b) < 0 or
                    all(w[name]["rms"] <= 32 * math.ulp(w[name]["mean"]) for w in (left, right))):
                raise ValueError("unresolved_fluctuation")
            scale = max(abs(a), abs(b))
            if not scale:
                raise ValueError("unresolved_relative_scale")
            values[name] = abs(b-a)/scale
            if _number(comparison["differences"][name][change]) != values[name]:
                raise ValueError("changed_port_difference")
        peak = max(values.values())
        summary = comparison[change]
        if (summary["unresolved"] or values.get(summary["worst"]) != peak
                or _number(summary["max_change"]) != peak or summary["within_limit"] is not (peak <= tol)):
            raise ValueError("changed_effect_summary")
        result.append((peak*100, summary["worst"]))
    return result, tol*100


def _plot(out, name, rows, limit, *, xlabel="Maximum relative change (%)", annotate_limit=False):
    from matplotlib import pyplot as plt
    from matplotlib.colors import to_rgb
    from matplotlib.ticker import NullLocator

    labels = [row[0] for row in rows]
    if (not 1 <= len(rows) <= 5 or len(set(labels)) != len(labels)
            or not all(label.strip() for label in labels)):
        raise ValueError("expected_distinct_labels")
    x = [v for _, _, pair in rows for v, _ in pair] + [limit]
    if min(x) <= 0:
        raise ValueError("log_axis_requires_positive_effects")
    lo, hi = math.floor(math.log10(min(x))), math.ceil(math.log10(max(x)))
    if lo == hi:
        lo -= 1
        hi += 1
    fig, ax = plt.subplots(figsize=(85/25.4, 68/25.4), dpi=150)
    fig.subplots_adjust(left=.306, bottom=.211, right=.949, top=.836)
    ax.set_xscale("log")
    ax.set_xlim(10**(lo-.28), 10**(hi+.28))
    ticks = [10.**i for i in range(lo, hi+1, math.ceil((hi-lo)/5))]
    ax.set_xticks(ticks, [f"{n:g}" for n in ticks])
    ax.xaxis.set_minor_locator(NullLocator())
    ax.set_xlabel(xlabel)
    ax.set_yticks(range(len(rows)), labels)
    ax.set_ylim(len(rows)-.5, -.5)
    ax.tick_params(axis="y", length=0, pad=5)
    ax.tick_params(axis="x", length=3, width=.65)
    ax.grid(axis="x", color="#D5DADE", linewidth=.45)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for j in range(len(rows)-1):
        ax.axhline(j+.5, lw=.45, color="#D5DADE", zorder=0)
    records, markers, gray = [], [], []
    for i, (label, color, marker) in enumerate((("Mean", "#16375B", "o"), ("RMS", "#B64807", "s"))):
        values = [pair[i][0] for _, _, pair in rows]
        positions = [j+(-.12 if i == 0 else .12) for j in range(len(rows))]
        artist, = ax.plot(values, positions, ls="none", color=color, marker=marker, markersize=4.6,
                          markerfacecolor=color if not i else "white", label=label, zorder=3)
        if list(artist.get_xdata()) != values or list(artist.get_ydata()) != positions:
            raise ValueError("changed_plotted_data")
        gray.append(sum(a*b for a,b in zip((.299,.587,.114), to_rgb(artist.get_color()), strict=True)))
        markers.append(artist.get_marker())
        records.extend((text, key, label, pair[i][0], pair[i][1], limit) for text, key, pair in rows)
    if len(set(markers)) != 2 or max(gray) > .65 or abs(gray[0]-gray[1]) < .12:
        raise ValueError("poor_grayscale_contrast")
    ax.axvline(limit, label=f"{limit:g}% limit", color="#454545", ls="--", lw=.9, zorder=1)
    if annotate_limit:
        _label_threshold(ax, limit)
    ax.legend(loc="lower center", bbox_to_anchor=(.33,1.035), ncol=3, frameon=False,
              handletextpad=.34, columnspacing=1.1, borderaxespad=0, handlelength=1.45)
    return finish_figure(out, name, fig, ax, records,
                         ["label", "effect", "statistic", "relative_change_pct", "port_metric", "limit_pct"])


def _label_threshold(ax, limit):
    """Print exact-side labels where a symbol touches the limit at final print size."""
    from matplotlib.transforms import Bbox

    ax.figure.canvas.draw()
    renderer = ax.figure.canvas.get_renderer()
    pt = renderer.points_to_pixels(1.)
    cutoff = ax.transData.transform((limit, 0))[0]
    markers = [(x,y,*ax.transData.transform((x,y))) for line in ax.lines if line.get_marker() in ("o","s")
               for x,y in line.get_xydata()]
    avoid = [Bbox.from_extents(u-3*pt,v-3*pt,u+3*pt,v+3*pt) for _,_,u,v in markers]
    for x,y,u,_ in markers:
        if abs(u-cutoff) > 3.5*pt:
            continue
        sign = -1 if x <= limit else 1
        for dx,dy in ((sign*6,0), (sign*6,-5), (sign*6,5), (-sign*10,0)):
            label = ax.annotate(f"{x:.4g}%", xy=(x,y), xytext=(dx,dy), textcoords="offset points",
                                va="center", ha="right" if dx < 0 else "left",
                                bbox=dict(facecolor="white", edgecolor="none", pad=.15))
            box = label.get_window_extent(renderer).padded(pt)
            if (ax.bbox.contains(*box.min) and ax.bbox.contains(*box.max)
                    and not box.x0 <= cutoff <= box.x1 and not any(box.overlaps(b) for b in avoid)):
                avoid.append(box)
                break
            label.remove()
        else:
            raise ValueError("threshold_label_collision")


def render(inputs, out):
    rows, sources, limits = [], [], set()
    for label, key, path in inputs:
        data = path.read_bytes()
        pair, limit = effects(json.loads(data), key)
        limits.add(limit)
        rows.append((label, key, pair))
        sources.append(dict(label=label, effect=key, sha256=hashlib.sha256(data).hexdigest()))
    if len(limits) != 1:
        raise ValueError("require_one_common_limit")
    setup_plot(out)
    info = _plot(out, "sensitivity", rows, limits.pop())
    manifest = dict(inputs=sources, figures=dict(sensitivity=info), smoothing=False)
    (out/"manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--row", nargs=3, action="append", required=True, metavar=("LABEL", "EFFECT", "JSON"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if any(k not in _PAIRS for _, k, _ in args.row):
        parser.error("Expected one of " + ", ".join(_PAIRS))
    render([(label, key, Path(path)) for label, key, path in args.row], args.out)

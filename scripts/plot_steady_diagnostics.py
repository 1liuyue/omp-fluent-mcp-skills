"""Plot terminal face-count distributions and batch residuals from pinned seed diagnostics."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

import numpy as np

if __package__:
    from .plot_network_study import finish_figure, setup_plot
else:
    from plot_network_study import finish_figure, setup_plot


def _positive(v):
    return type(v) in (int, float) and math.isfinite(v) and v > 0


def validate(data):
    row = data["observation"]
    series = row["series"]
    if (data["scope"] != "steady_network_terminal_diagnostic" or data["grid_independence"] != "UNKNOWN"
            or row["mesh_sha256"] != data["mesh"]["mesh_sha256"]
            or any(not isinstance(h, str) or len(h) != 64 or set(h) - set("0123456789abcdef")
                   for h in (row["mesh_sha256"], row["receipt_sha256"], series["step_sha256"]))
            or not series["wall_zone"] or type(row["cells"]) is not int or row["cells"] <= 0
            or row["cells"] != data["mesh"]["cells"]
            or row["stop"] not in ("converged", "iteration_limit")):
        raise ValueError("wrong_terminal_diagnostic")
    y = series["y_plus"]
    if (not y or type(series["face_count"]) is not int or len(y) != series["face_count"]
            or len(y) != data["mesh"]["wall_faces"]
            or len(y) != data["mesh"]["prism_columns"]["traced_columns"]
            or any(type(v) not in (int, float) or not math.isfinite(v) or v < 0 for v in y)):
        raise ValueError("invalid_wall_samples")
    stats = dict(min=min(y), max=max(y), median=np.median(y), mean=np.mean(y), p95=np.percentile(y, 95))
    if any(type(row["y_plus"][k]) not in (int, float)
           or not math.isclose(v, row["y_plus"][k], rel_tol=1e-12) for k, v in stats.items()):
        raise ValueError("changed_wall_distribution")
    stride = series["batch_iterations"]
    history = series["continuity"]
    if (type(stride) is not int or stride < 1 or not history or not _positive(series["continuity_limit"])
            or type(row["iterations"]) is not int or row["iterations"] <= 0
            or len(history) != (row["iterations"] - 1) // stride + 1
            or any(type(t) is not int or t != min(i * stride, row["iterations"]) or not _positive(v)
                   for i, (t, v) in enumerate(history, 1))
            or not _positive(row["residuals"]["continuity"])
            or history[-1][1] != row["residuals"]["continuity"]):
        raise ValueError("incomplete_continuity_history")
    return series


def _read(levels):
    if (not 1 <= len(levels) <= 3 or any(not label.strip() for label, _, _ in levels)
            or len({label for label, _, _ in levels}) != len(levels)):
        raise ValueError("one_to_three_unique_levels_required")
    inputs, curves = [], []
    for label, path, expected in levels:
        raw = Path(path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError("changed_diagnostic")
        data = json.loads(raw)
        series = validate(data)
        row = data["observation"]
        inputs.append(dict(label=label, sha256=expected, receipt_sha256=row["receipt_sha256"],
                           mesh_sha256=row["mesh_sha256"], cells=row["cells"], stop=row["stop"],
                           iterations=row["iterations"], blockers=row["blockers"], cores=row["requested_cores"]))
        curves.append(series)
    if (len({(s["step_sha256"], s["wall_zone"], s["continuity_limit"]) for s in curves}) != 1
            or any(b["cells"] <= a["cells"] for a, b in zip(inputs, inputs[1:]))
            or len({r["mesh_sha256"] for r in inputs}) != len(inputs)):
        raise ValueError("incompatible_steady_levels")
    return inputs, curves


def _plot(out, inputs, curves, wall):
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator, FuncFormatter

    fig, ax = plt.subplots(figsize=(85/25.4, 68/25.4), dpi=150)
    fig.subplots_adjust(left=.224, bottom=.198, right=.95, top=.854)
    records = []
    for i, (meta, data) in enumerate(zip(inputs, curves, strict=True)):
        label = meta["label"]
        style = dict(color=("#16375B", "#C5500B", "#237B70")[i], ls=("-", "--", "-.")[i],
                     lw=1.15, label=label)
        if wall:
            x = sorted(data["y_plus"])
            y = [100 * n / len(x) for n in range(1, len(x) + 1)]
            ax.step([0., *x], [0., *y], where="post", **style)
        else:
            x, y = zip(*data["continuity"], strict=True)
            ax.plot(x, y, **style)
        records.extend((label, a, b) for a, b in zip(x, y, strict=True))
    if wall:
        ax.set(xlabel="Wall y⁺", ylabel="Cumulative wall faces (%)", ylim=(0, 104),
               xlim=(0, 1.04 * max(1., max(r[1] for r in records))))
        ax.set_yticks(range(0, 101, 20))
        ax.xaxis.label.set_fontfamily("DejaVu Sans")
        name, fields = "wall", ["level", "y_plus", "cumulative_faces_pct"]
    else:
        ax.set(xlabel="Iteration", ylabel="Continuity residual", yscale="log")
        ax.axhline(curves[0]["continuity_limit"], color="#505459", ls=":", lw=.9, zorder=0)
        ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _: f"{value:g}"))
        ax.set_xlim(0, max(r[1] for r in records)*1.025)
        name, fields = "continuity", ["level", "iteration", "continuity_residual"]
    ax.xaxis.set_major_locator(MaxNLocator(5, integer=not wall))
    ax.tick_params(direction="in", top=True, right=True, width=.65, length=3, pad=5.5)
    ax.set_axisbelow(True)
    ax.grid(axis="y", color="#D5DADE", linewidth=.4)
    ax.legend(loc="lower center", bbox_to_anchor=(.5, 1.035), ncol=len(inputs), frameon=False,
              handlelength=1.9, handletextpad=.45, columnspacing=1.4, borderaxespad=0)
    return finish_figure(out, name, fig, ax, records, fields)


def render(levels, out):
    inputs, curves = _read(levels)
    setup_plot(out)
    figures = {name: _plot(out, inputs, curves, name == "wall") for name in ("wall", "continuity")}
    manifest = dict(scope="terminal_diagnostics_only", inputs=inputs, figures=figures, smoothing=False,
                    wall_weight="face_count", continuity_limit=curves[0]["continuity_limit"])
    (out/"manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--level", nargs=3, action="append", required=True, metavar=("LABEL", "DATA", "SHA256"))
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    render(args.level, args.out)

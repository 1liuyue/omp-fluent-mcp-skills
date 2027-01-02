"""Physical maps and method plots for evidence-first publication jobs."""

from __future__ import annotations

import numpy as np

from .planes import project
from .regions import polygons_for

BLUE, RED = "#205e91", "#b64020"
INK, TEAL = "#182c3a", "#01776e"


def read_marks(pdf):
    from itertools import combinations
    import pymupdf
    from PIL import Image

    with pymupdf.open(pdf) as document:
        page = document[0]
        marks = []
        for block in page.get_text("dict", flags=0)["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    if span["text"].strip():
                        marks.append([span["text"], *[round(n, 2) for n in span["bbox"]]])
        if not marks or any(
            x < -1 or y < -1 or u > page.rect.width + 1 or v > page.rect.height + 1 for _, x, y, u, v in marks
        ):
            raise ValueError("VIZ_LABEL_CLIPPED")
        for (label, x, y, u, v), (other, a, b, c, d) in combinations(marks, 2):
            overlap = max(0, min(u, c) - max(a, x)) * max(0, min(v, d) - max(b, y))
            # Ignore font ascent/descent whitespace, reject substantial overprinting.
            if overlap > 0.23 * min((u - x) * (v - y), (c - a) * (d - b)):
                raise ValueError(f"VIZ_TEXT_COLLISION {label!r} and {other!r}")
        with Image.open(pdf.with_suffix(".png")) as image:
            if not image.convert("L").point(lambda p: 255 if p < 240 else 0).getbbox():
                raise ValueError("VIZ_BLANK_PANEL")
        return marks


def _limits(data):
    points = np.concatenate([project(d.points_m, normal=d.normal)[0] for d in data])
    low, high = points.min(0), points.max(0)
    return low[0], high[0], low[1], high[1]


def _axis(ax, extent):
    from matplotlib.ticker import MaxNLocator, FuncFormatter

    a, b, c, d = extent
    ax.set(xlim=(a, b), ylim=(c, d), aspect="equal", xlabel="x (mm)", ylabel="y (mm)")
    for axis in (ax.xaxis, ax.yaxis):
        axis.set_major_locator(MaxNLocator(4))
        axis.set_major_formatter(FuncFormatter(lambda x, _: f"{x * 1000:g}"))
    ax.apply_aspect()


def _polygons(ax, polygons, values, cmap, limits):
    import shapely as sh
    from matplotlib.collections import PolyCollection
    from matplotlib.colors import Normalize

    x, y = ax.get_xlim(), ax.get_ylim()
    keep = sh.intersects(polygons, sh.box(x[0], y[0], x[1], y[1]))
    polys, ids = sh.get_parts(polygons[keep], return_index=True)
    valid = sh.area(polys) > 0
    polys, z = polys[valid], np.asarray(values)[keep][ids[valid]]
    if not len(polys):
        raise ValueError("VIZ_EMPTY_WINDOW")
    lengths = sh.get_num_coordinates(polys)
    coords = sh.get_coordinates(polys)
    paths = (
        coords.reshape(len(z), -1, 2)
        if np.all(lengths == lengths[0])
        else np.split(coords, lengths.cumsum()[:-1])
    )
    artist = PolyCollection(
        paths,
        array=z,
        norm=Normalize(*limits),
        cmap=cmap,
        closed=False,
        antialiased=False,
        edgecolors="none",
        rasterized=True,
    )
    ax.add_collection(artist, autolim=False)
    return artist


def _outline(ax, surface, color="#455461", lw=0.55):
    import shapely as sh
    from matplotlib.collections import LineCollection

    parts = sh.get_parts(surface.boundary)
    ax.add_collection(
        LineCollection([np.asarray(p.coords) for p in parts], linewidths=lw, colors=color, zorder=3),
        autolim=False,
    )


def _region(ax, surface, color, hatch):
    from matplotlib.path import Path
    from matplotlib.patches import PathPatch
    import shapely as sh

    for part in sh.get_parts(surface):
        if part.area <= 0:
            continue
        paths = [Path(np.asarray(r.coords)) for r in (part.exterior, *part.interiors)]
        ax.add_patch(
            PathPatch(
                Path.make_compound_path(*paths),
                facecolor="#fafafa",
                edgecolor=color,
                hatch=hatch,
                lw=0.55,
                zorder=1,
            )
        )


def _bar(fig, rect, cmap, bounds, name):
    from matplotlib.cm import ScalarMappable
    from matplotlib.colors import Normalize

    bar = fig.colorbar(
        ScalarMappable(norm=Normalize(*bounds), cmap=cmap), cax=fig.add_axes(rect), orientation="horizontal"
    )
    bar.set_ticks(np.linspace(*bounds, 5), labels=[f"{v:.4g}" for v in np.linspace(*bounds, 5)])
    bar.ax.set_xlabel(name, labelpad=2)
    bar.ax.tick_params(length=2, pad=2)


def _mark(ax, xy, marker="o"):
    x, y = xy
    if ax.get_xlim()[0] <= x <= ax.get_xlim()[1] and ax.get_ylim()[0] <= y <= ax.get_ylim()[1]:
        ax.plot(
            x, y, marker=marker, ms=6, markerfacecolor="none", mec="white", mew=1, clip_on=False, zorder=6
        )
        ax.plot(x, y, marker=marker, ms=4, markerfacecolor="none", mec=INK, mew=0.8, clip_on=False, zorder=7)


def _map(ax, data, values, extent, bounds, cmap, polys=None, recon=None):
    _axis(ax, extent)
    if recon is not None:
        recon.draw(ax, cmap, *bounds, window=extent if not recon.sigma else None)
        ax.set(xlim=extent[:2], ylim=extent[2:])
    else:
        if polys is None:
            polys = polygons_for(project(data.points_m, normal=data.normal)[0], data.faces)
        _polygons(ax, polys, values, cmap, bounds)
    ax.set_facecolor("#f4f6f7")


def _heading(ax, index, title):
    ax.set_title(title, color=INK, pad=6, parse_math=False)
    ax.set_title(chr(97 + index), loc="left", fontweight="bold", fontsize=8, pad=6)


def _pair(fig, y, h):
    return [fig.add_axes([0.087 + i * 0.488, y, 0.39, h]) for i in range(2)]


def _thermal(fig, data, bundle, small):
    from matplotlib.patches import Patch

    s, result = bundle["stats"], bundle["overlay"]
    labels = s["labels"]
    extent = _limits(data)
    axes = _pair(fig, 0.785, 0.169) if small else _pair(fig, 0.638, 0.307)
    for i, ax in enumerate(axes):
        _map(ax, data[i], bundle["values"][i], extent, s["range"], "inferno")
        _outline(ax, bundle["sides"][i].surface, "#f0eeee")
        native = s["native"][i]
        for pk in native["peaks"][:12]:
            _mark(ax, pk["xy_m"])
        if small:
            ax.set(xticks=[], yticks=[], xlabel="", ylabel="")
        _heading(ax, i, f"{labels[i]}  {native['maximum']:.2f} °C")
    _bar(
        fig,
        [0.14, 0.738, 0.72, 0.014] if small else [0.26, 0.564, 0.5, 0.015],
        "inferno",
        s["range"],
        "Temperature (°C)",
    )
    if not result:
        for i, row in enumerate(s["native"]):
            fig.text(
                0.28 + 0.48 * i,
                0.34,
                f"{row['area_m2'] * 1e6:.6g} mm²\nMean  {row['mean']:.2f} °C\nP95  {row['p95']:.2f} °C",
                ha="center",
                linespacing=1.6,
            )
        fig.text(0.52, 0.09, "Native areas only", ha="center")
        return axes
    a, b = result.sides
    ax = fig.add_axes([0.145, 0.46, 0.75, 0.179] if small else [0.074, 0.17, 0.427, 0.305])
    delta_axis = ax
    _axis(ax, extent)
    ax.set_facecolor("#374451")
    if small:
        ax.set(xlabel="", ylabel="", xticks=[], yticks=[])
    v = float(abs(result.delta).max())
    bound = float(np.ceil(v / 10 ** np.floor(np.log10(v))) * 10 ** np.floor(np.log10(v))) if v else 1.0
    _polygons(ax, result.pieces, result.delta, "RdBu_r", (-bound, bound))
    legend = []
    for i, (x, y, hatch, color) in enumerate(((a, b, "////", "#55555b"), (b, a, "....", "#6f5b36"))):
        area = x.surface.difference(y.surface)
        if area.area:
            _region(ax, area, color, hatch)
            legend.append(Patch(facecolor="white", edgecolor=color, hatch=hatch, label=f"{labels[i]} only"))
    if legend:
        fig.legend(
            handles=legend,
            ncol=2,
            loc="center",
            bbox_to_anchor=(0.52, 0.437) if small else (0.284, 0.095),
            handlelength=1.35,
        )
    _heading(ax, 2, f"{labels[1]} − {labels[0]}" if v else "No temperature change")
    _bar(
        fig,
        [0.14, 0.394, 0.72, 0.014] if small else [0.115, 0.056, 0.33, 0.014],
        "RdBu_r",
        (-bound, bound),
        "Temperature difference (K)",
    )
    ax = fig.add_axes([0.115, 0.045, 0.77, 0.255] if small else [0.568, 0.101, 0.395, 0.372])
    ax.set(xlim=(0, 1), ylim=(0, 1))
    ax.set_axis_off()
    _heading(ax, 3, "Common area")
    ax.text(0.5, 0.92, f"{s['area_m2'] * 1e6:.6g} mm²", ha="center")
    ax.text(
        0.5, 0.82, "    ".join(f"{l}  {x['coverage']:.1%}" for l, x in zip(labels, s["common"])), ha="center"
    )
    offset = 0
    for key, color in (("cooler", BLUE), ("equal", "#d4d9dc"), ("warmer", RED)):
        width = s["fractions"][key]
        ax.barh(0.676, width, left=offset, height=0.09, color=color)
        offset += width
    for x, key, color in ((0, "cooler", BLUE), (0.5, "equal", INK), (1, "warmer", RED)):
        align = "left" if x == 0 else "right" if x == 1 else "center"
        ax.text(x, 0.515, key.capitalize(), color=color, ha=align)
        ax.text(x, 0.42, f"{s['fractions'][key]:.2%}", color=color, ha=align, fontweight="bold")
    ax.axhline(0.34, color="#9ba8b2", lw=0.55)
    for y, key, title in (
        (0.218, "mean_delta", "Mean difference"),
        (0.097, "p95_difference", "P95 difference"),
    ):
        ax.text(0, y, title)
        ax.text(1, y, f"{s[key]:+.2f} K", ha="right", fontweight="bold", color=RED if s[key] > 0 else BLUE)
    if any(s["excluded_peaks"]):
        excluded = ", ".join(l for l, k in zip(labels, s["excluded_peaks"]) if k)
        ax.text(0.5, -0.053, f"Excluded peaks: {excluded}", ha="center", color=INK)
    return [*axes, delta_axis, ax]


def _ecdf(fig, data, bundle, small):
    import shapely as sh
    from .distributions import distribution

    s, result = bundle["stats"], bundle["overlay"]
    axes = (
        _pair(fig, 0.304, 0.545)
        if not small
        else [fig.add_axes([0.17, 0.645 - i * 0.49, 0.77, 0.25]) for i in range(2)]
    )
    if not result:
        axes[1].remove()
        axes = axes[:1]
        axes[0].set_position([0.19, 0.315, 0.72, 0.525])
    for k, ax in enumerate(axes):
        scope = ("native", "common")[k]
        _heading(ax, k, ("Native areas", "Common area")[k])
        ax.set(
            xlabel="Temperature (°C)", ylabel="Cumulative area fraction", ylim=(-0.015, 1.04), xlim=s["range"]
        )
        ax.axhline(0.95, ls=":", lw=0.6, color="#424d5b")
        ax.grid(axis="y", lw=0.5, color="#d8dcdf")
        # Use the empty lower-right part only if the entire box is below
        # both curves. Otherwise retain the full CDF without occluding it.
        cut = max(row["p95"] for row in s[scope])
        pos = (cut - s["range"][0]) / np.ptp(s["range"])
        tail = pos < 0.55
        inset = ax.inset_axes([0.59, 0.325, 0.375, 0.355]) if tail else None
        if inset:
            from matplotlib.ticker import MaxNLocator

            inset.set_ylim(0.947, 1.005)
            inset.set_yticks([0.95, 1])
            inset.set_xlim(min(x["p95"] for x in s[scope]) - 1, max(x["maximum"] for x in s[scope]) + 1)
            inset.xaxis.set_major_locator(MaxNLocator(2))
        for i, (side, color) in enumerate(zip(bundle["sides"], (BLUE, RED))):
            idx = (result.left, result.right)[i] if result else None
            weights = (
                sh.area(side.polygons) if not k else np.bincount(idx, result.area, minlength=len(side.values))
            )
            info, x, y = distribution(side.values, weights)
            x = np.r_[s["range"][0], x, s["range"][1]]
            y = np.r_[0, y, 1]
            label = s["labels"][i]
            for axis in (ax, inset) if inset else (ax,):
                axis.step(x, y, where="post", color=color, lw=0.9, ls="-" if not i else "--")
                axis.plot(info["p95"], 0.95, "o" if not i else "s", color=color, ms=3, mew=0.6)
            area = info["area_m2"] * 1e6
            item = f"{label}   {area:.6g} mm²   P95 {info['p95']:.2f} °C"
            anchor = -0.373 if small else -0.334
            ax.text(
                0.59, anchor - 0.105 * i, item, ha="center", va="center", color=color, transform=ax.transAxes
            )
            ax.plot(
                [0.022, 0.11],
                [anchor - 0.105 * i] * 2,
                transform=ax.transAxes,
                clip_on=False,
                color=color,
                lw=0.85,
                ls="-" if not i else "--",
            )
            ax.plot(
                0.067,
                anchor - 0.105 * i,
                marker="o" if not i else "s",
                ms=3,
                mew=0.5,
                color=color,
                transform=ax.transAxes,
                clip_on=False,
            )
        if k:
            ax.text(
                0.5,
                1.18 if small else 1.145,
                "Coverage   " + "   ".join(f"{x['coverage']:.2%}" for x in s["common"]),
                ha="center",
                transform=ax.transAxes,
            )
    return axes


def _direction(fig, data, bundle, small):
    from matplotlib.colors import ListedColormap
    from matplotlib.patches import Patch, Rectangle

    q, result, stats = bundle["question"], bundle["overlay"], bundle["stats"]
    count = 2 if q.window_m else 1
    colors = ("#073b60", "#a0a5a9", "#f2b558")
    signs = np.sign(result.delta)
    if count == 1:
        axes = [fig.add_axes([0.15, 0.26, 0.72, 0.61])]
    elif small:
        axes = [fig.add_axes([0.16, 0.598 - i * 0.408, 0.74, 0.302]) for i in range(2)]
    else:
        axes = _pair(fig, 0.263, 0.587)
    extent = _limits(data)
    for i, ax in enumerate(axes):
        _axis(ax, q.window_m if i else extent)
        _polygons(ax, result.pieces, signs, ListedColormap(colors), (-1.5, 1.5))
        _heading(ax, i, "Detail" if i else "Common area")
    if q.window_m:
        x, u, y, v = q.window_m
        axes[0].add_patch(Rectangle((x, y), u - x, v - y, fill=False, lw=0.85, edgecolor=INK, ls="--"))
    a, b = stats["labels"]
    fig.text(
        0.5, 0.962 if small else 0.955, f"Temperature change    {b} − {a}", ha="center", fontweight="bold"
    )
    handles = [
        Patch(fc=color, ec=INK, lw=0.55, label=f"{label}  {stats['fractions'][key]:.2%}")
        for label, key, color in zip(("Cooler", "Equal", "Warmer"), ("cooler", "equal", "warmer"), colors)
    ]
    fig.legend(handles=handles, loc="center", bbox_to_anchor=(0.5, 0.06), ncol=1 if small else 3)
    return axes


def sheet_layout(role, bundle, style):
    small = style["width_mm"] < 130
    chart = role if role != "main" else ("thermal" if bundle["sides"] else "method")
    natural = (
        169
        if small
        else {"thermal": 181, "distribution": 86, "direction": 109, "transect": 157, "method": 148}[chart]
    )
    minimum = 160 if small else 75 if chart in ("direction", "distribution") else 140
    maximum = style.get("max_height_mm", natural)
    if maximum >= minimum:
        return chart, min(maximum, natural), None
    # Partition only at the gutter between complete rows. Preserve the same
    # scale bars, band definitions, font sizes and global panel letters.
    if not style.get("allow_split"):
        raise ValueError("VIZ_NO_FEASIBLE_LAYOUT")
    if chart == "thermal" and bundle["overlay"]:
        split = (0.686 if small else 0.504, 2)
    elif chart == "method":
        split = (0.389 if small else 0.436, 3)
    elif chart == "transect":
        split = (0.646 if small else 0.428, 2)
    elif (
        small
        and chart in ("distribution", "direction")
        and (bundle["overlay"] if chart == "distribution" else bundle["question"].window_m)
    ):
        split = (0.515, 1)
    else:
        raise ValueError("VIZ_NO_FEASIBLE_LAYOUT")
    fraction, _ = split
    if maximum < minimum * max(fraction, 1 - fraction):
        raise ValueError("VIZ_NO_FEASIBLE_LAYOUT")
    return chart, min(natural, maximum / max(fraction, 1 - fraction)), split


def draw_product(role, plan, bundle, png, style):
    from matplotlib.figure import Figure
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from .print_bundle import export_print

    width = style["width_mm"]
    small = width < 130
    chart, height, split = sheet_layout(role, bundle, style)
    fig = Figure(figsize=(width / 25.4, height / 25.4), dpi=style["dpi"])
    FigureCanvasAgg(fig)
    draw = {
        "thermal": _thermal,
        "distribution": _ecdf,
        "direction": _direction,
        "transect": _transect,
        "method": _method,
    }[chart]
    axes = draw(fig, [f.data for f in plan.fields], bundle, small)
    letters = {str(i): chr(97 + i) for i in range(len(axes))}
    fig.canvas.draw()
    coverage = []
    pixels = np.asarray(fig.canvas.buffer_rgba())
    for ax in axes:
        x, y, u, v = np.rint(ax.bbox.extents).astype(int)
        region = pixels[pixels.shape[0] - v : pixels.shape[0] - y, x:u, :3]
        if not region.size or not np.ptp(region):
            raise ValueError("VIZ_BLANK_PANEL")
        coverage.append(
            dict(
                rect_pt=[round(c * 72 / fig.dpi, 3) for c in ax.bbox.extents],
                ink_fraction=float(np.mean(np.any(region < 244, axis=2))),
            )
        )
    sheet = None
    bbox = None
    if split:
        from matplotlib.transforms import Bbox

        fraction, count = split
        bottom = png.with_name(png.stem + ".part-2.png")
        bottom_box = Bbox.from_extents(0, 0, width / 25.4, height * fraction / 25.4)
        bbox = Bbox.from_extents(0, height * fraction / 25.4, width / 25.4, height / 25.4)
        lower = {k: v for k, v in letters.items() if int(k) >= count}
        letters = {k: v for k, v in letters.items() if int(k) < count}
        fig.savefig(bottom, bbox_inches=bottom_box)
        check = export_print(fig, bottom, dict(style, panel_letters=lower), bbox_inches=bottom_box)
        check.update(panels=coverage[count:])
        sheet = dict(stem=bottom.stem, print_qc=check, marks=read_marks(bottom.with_suffix(".pdf")))
        coverage = coverage[:count]
        for panel in coverage:
            for j in (1, 3):
                panel["rect_pt"][j] -= height * fraction * 72 / 25.4
    fig.savefig(png, bbox_inches=bbox)
    qc = export_print(fig, png, dict(style, panel_letters=letters), bbox_inches=bbox)
    if sheet:
        qc["continuation"] = sheet
    qc.update(
        panels=coverage,
        composition="stacked" if small else "paired",
        label_overlap_limit=0.23,
        region_segments=[sum(r["segment_start"] for r in rows) for rows in bundle["rows"]],
        scale_policy="equal_physical_aspect",
    )
    fig.clear()
    return qc, read_marks(png.with_suffix(".pdf"))


def _line(ax, line):
    p = np.array(line).reshape(2, 2)
    ax.plot(*p.T, color="white", lw=1.0, zorder=4)
    ax.plot(*p.T, color=INK, ls="--", lw=0.6, zorder=5)
    for i, xy in enumerate(p):
        ax.annotate(
            "S" + str(i + 1),
            xy,
            xytext=(2 if not i else -2, 3),
            ha="left" if not i else "right",
            textcoords="offset points",
            bbox=dict(facecolor="white", edgecolor="none", pad=0.65),
            zorder=7,
        )


def _profile(ax, rows, q, unit, segmented):
    from matplotlib.collections import LineCollection
    from matplotlib.ticker import MaxNLocator

    x = np.array([r["distance_m"] * 1000 for r in rows])
    y = np.array([r["original"] for r in rows])
    segments = [[(r[k] * 1000, r["original"]) for k in ("start_m", "end_m")] for r in rows]
    ax.add_collection(LineCollection(segments, colors=RED, linewidths=0.85))
    bounds = [i for i, r in enumerate(rows) if r["segment_start"]] + [len(rows)]
    for j, (i, stop) in enumerate(zip(bounds, bounds[1:])):
        cut = rows[i:stop]
        if not segmented and any(r["at_midpoint"] is not None for r in cut):
            ax.plot(
                [(r["start_m"] + r["end_m"]) * 500 for r in cut],
                [r["at_midpoint"] for r in cut],
                color=TEAL,
                lw=0.9,
            )
    ax.plot(x, y, ls="none", marker="o", ms=2.9, mew=0.65, mec=RED, mfc="white")
    length = np.linalg.norm(np.subtract(q.profile_m[:2], q.profile_m[2:])) * 1000
    ax.set(xlim=(min(0, x.min()), max(length, x.max())), ylabel=unit)
    ax.yaxis.set_major_locator(MaxNLocator(4))
    ax.grid(axis="y", lw=0.5, color="#dbdfe2")
    ax.margins(y=0.1)
    return bounds


def _transect(fig, data, bundle, small):
    import shapely as sh
    from matplotlib.patches import Rectangle

    q, s = bundle["question"], bundle["stats"]
    extent = q.window_m or _limits(data)
    axes = _pair(fig, 0.758, 0.181) if small else _pair(fig, 0.559, 0.374)
    charts = (
        [fig.add_axes([0.17, 0.445 - i * 0.282, 0.78, 0.145]) for i in range(2)]
        if small
        else _pair(fig, 0.177, 0.225)
    )
    names = list(dict.fromkeys(name for d in data for name, n in d.regions))
    for i, (ax, chart, d, rows) in enumerate(zip(axes, charts, data, bundle["rows"])):
        polys = polygons_for(project(d.points_m, normal=d.normal)[0], d.faces)
        _map(ax, d, bundle["values"][i], extent, s["range"], "inferno", polys)
        offset = 0
        for _, n in d.regions:
            _outline(ax, sh.coverage_union_all(polys[offset : offset + n]), "#e9e6d9")
            offset += n
        _line(ax, q.profile_m)
        _mark(ax, s["native"][i]["peaks"][0]["xy_m"])
        pk = max(rows, key=lambda r: r["original"])
        if pk["cell"] != s["native"][i]["peaks"][0]["index"]:
            _mark(ax, (pk["x_m"], pk["y_m"]), "D")
        label = s["labels"][i]
        distance = s["profiles"][i]["peak_offsets_m"][0] * 1000
        if small:
            ax.set(xlabel="", ylabel="", xticks=[], yticks=[])
        _heading(
            ax, i, f"{label}  {distance:.3g} mm" if small else f"{label}    Peak offset {distance:.3g} mm"
        )
        if not small:
            ax.tick_params(axis="x", pad=5)
        _heading(chart, i + 2, f"{label}    Line peak {pk['original']:.2f} °C")
        bounds = _profile(chart, rows, q, "Temperature (°C)", True)
        a, b = chart.get_xlim()
        previous_label = -np.inf
        pitch = (b - a) * fig.dpi / (chart.bbox.width * 72)
        lower = -0.495 if small else -0.32
        for j, (start, end) in enumerate(zip(bounds, bounds[1:])):
            x = rows[start]["start_m"] * 1000
            w = rows[end - 1]["end_m"] * 1000 - x
            k = names.index(rows[start]["region"])
            if j:
                chart.axvline(x, ls=":", color="#787f88", lw=0.55)
            transform = chart.get_xaxis_transform()
            chart.add_patch(
                Rectangle(
                    (x, lower),
                    w,
                    0.105,
                    transform=transform,
                    clip_on=False,
                    fc=("#d6dfeb", "#f6daa7", "#b9dfd8")[k % 3],
                    ec="#51606f",
                    lw=0.53,
                    hatch=("", "///", "...")[k % 3],
                )
            )
            narrow = w / (b - a) * chart.bbox.width * 72 / fig.dpi < 15
            y = lower - (0.177 if small else 0.13) if narrow else lower + 0.0525
            pos = x + w / 2
            if narrow:
                pos = max(pos, previous_label + 15 * pitch)
                previous_label = pos
                if pos > b + 4 * pitch:
                    raise ValueError("VIZ_REGION_LABEL_OVERFLOW")
            chart.text(
                pos,
                y,
                f"R{k + 1}",
                transform=transform,
                ha="center",
                va="center",
                bbox=None if narrow else dict(fc="white", ec="none", alpha=0.9, pad=0.2),
            )
            if narrow:
                chart.plot(
                    [x + w / 2, pos],
                    [lower, y + (0.1 if small else 0.065)],
                    transform=transform,
                    lw=0.55,
                    color=INK,
                    clip_on=False,
                )
    low, high = zip(*(ax.get_ylim() for ax in charts))
    for ax in charts:
        ax.set_ylim(min(low), max(high))
    _bar(
        fig,
        [0.14, 0.70, 0.72, 0.016] if small else [0.29, 0.488, 0.43, 0.015],
        "inferno",
        s["range"],
        "Temperature (°C)",
    )
    fig.text(0.52, 0.042, "Distance from S1 towards S2 (mm)", ha="center")
    fig.text(0.52, 0.014, "      ".join(f"R{i + 1}   {name}" for i, name in enumerate(names)), ha="center")
    return [*axes, *charts]


def _arrows(ax, d, extent, ref):
    from .diagnostics import centroids

    xy, uv = project(d.points_m, d.vectors, d.normal)
    centers, _ = centroids([xy[list(f)] for f in d.faces])
    a, b, c, e = extent
    scale = (b - a) * 0.108 / ref
    # Keep both ends and the complete head inside the frame.
    pad = (b - a) * 0.025
    shift = uv * scale / 2
    inside = np.all(
        (centers - abs(shift) > [a + pad, c + pad]) & (centers + abs(shift) < [b - pad, e - pad]), axis=1
    )
    inside &= np.linalg.norm(uv, axis=1) > ref * 0.08
    points = np.flatnonzero(inside)
    if not len(points):
        raise ValueError("VIZ_NO_VISIBLE_VECTORS")
    # Select by complete arrow footprints in projected physical coordinates.
    radii = np.linalg.norm(shift, axis=1) + 0.026 * (b - a)
    keep = []
    for i in points[np.argsort(-radii[points], kind="stable")]:
        if all(
            np.linalg.norm(centers[i] - centers[j]) > max(0.105 * (b - a), radii[i] + radii[j]) for j in keep
        ):
            keep.append(i)
        if len(keep) >= 64:
            break
    indices = np.array(keep)
    arrows = ax.quiver(
        *centers[indices].T,
        *uv[indices].T,
        angles="xy",
        pivot="mid",
        units="width",
        scale_units="xy",
        scale=1 / scale,
        color=INK,
        edgecolor="white",
        linewidth=0.5,
        width=0.012,
    )
    ax.quiverkey(arrows, 0.23, -0.32, ref, f"{ref:g} m/s", labelpos="E", coordinates="axes")


def _method(fig, data, bundle, small):
    from matplotlib.patches import Rectangle

    d, q, s = data[0], bundle["question"], bundle["stats"]
    extent, rows = _limits(data), bundle["rows"][0]
    window = q.window_m or extent
    axes = (
        [fig.add_axes([0.18, 0.808, 0.64, 0.144]), *_pair(fig, 0.546, 0.172)]
        if small
        else [fig.add_axes([0.065 + i * 0.322, 0.637, 0.257, 0.285]) for i in range(3)]
    )
    cmap = "viridis" if q.field_id == "speed" else "inferno"
    recon = bundle["recon"].get("source-0")
    for i, ax in enumerate(axes):
        _map(
            ax,
            d,
            bundle["values"][0],
            window if i else extent,
            s["range"],
            cmap,
            recon=recon if i == 2 else None,
        )
        if i:
            _line(ax, q.profile_m)
            if q.reference_speed:
                _arrows(ax, d, window, q.reference_speed)
        elif q.window_m:
            a, b, c, e = window
            ax.add_patch(Rectangle((a, c), b - a, e - c, fill=False, lw=0.95, color=RED, zorder=4))
            ax.annotate(
                "Detail",
                (a, e),
                (0.2, 0.91),
                textcoords="axes fraction",
                arrowprops=dict(arrowstyle="->", lw=0.75, color=RED),
                color=RED,
                bbox=dict(fc="white", ec="none", pad=0.6),
            )
        _heading(ax, i, (q.source.label, "Cell values", "Reconstruction" if recon else "Raw reference")[i])
        if small:
            ax.set(xlabel="", ylabel="", xticks=[], yticks=[])
    unit = d.unit.replace("degC", "°C")
    name = "Speed" if q.field_id == "speed" else "Temperature"
    _bar(
        fig,
        [0.17, 0.445, 0.69, 0.014] if small else [0.335, 0.505, 0.35, 0.016],
        cmap,
        s["range"],
        f"{name} ({unit})",
    )
    profile = fig.add_axes([0.175, 0.205, 0.755, 0.115] if small else [0.098, 0.232, 0.858, 0.157])
    bias = fig.add_axes(
        [0.175, 0.081, 0.755, 0.065] if small else [0.098, 0.09, 0.858, 0.083], sharex=profile
    )
    _profile(profile, rows, q, f"{name} ({unit})", False)
    p = s["profiles"][0]
    summary = f"Raw peak {p['raw_peak']:.4g}"
    if p["at_peak"] is not None:
        summary += f"     Reconstructed at same centre {p['at_peak']:.4g}"
    if p["peak_shift_m"] is not None:
        summary += f"     Peak shift {p['peak_shift_m'] * 1000:+.3g} mm"
    if small:
        summary = summary.replace("Reconstructed at same centre", "At peak").replace(
            "     Peak shift", "\nPeak shift"
        )
    _heading(profile, 3, summary)
    profile.tick_params(labelbottom=False)
    for start, stop in p["gaps_m"]:
        for ax in (profile, bias):
            ax.axvspan(start * 1000, stop * 1000, color="#eceff1", lw=0)
        if (stop - start) * 1000 / np.ptp(profile.get_xlim()) > 0.12:
            profile.text(
                (start + stop) * 500,
                0.5,
                "Outside\nselection",
                ha="center",
                va="center",
                transform=profile.get_xaxis_transform(),
            )
    for i, j in p["reversals"]:
        profile.axvspan(
            rows[i]["distance_m"] * 1000,
            rows[j]["distance_m"] * 1000,
            facecolor="#ead394",
            lw=0,
            alpha=0.45,
            zorder=0,
        )
    bias.axhline(0, lw=0.6, color="#71808a")
    for row in rows:
        if row["bias"] is None:
            continue
        x = row["distance_m"] * 1000
        value = row["bias"]
        color = RED if value > 0 else BLUE
        bias.vlines(x, 0, value, lw=0.85, color=color)
        bias.plot(x, value, marker="o" if value >= 0 else "s", ms=2.6, mew=0.55, color=color)
    bias.set(ylabel="Bias", xlabel="Distance from S1 towards S2 (mm)")
    text = "Reconstructed − original"
    if p["bias_min"] is not None:
        text += f"    [{p['bias_min']:+.3g}, {p['bias_max']:+.3g}] {unit}"
    if p["reversals"] and not small:
        text += "     Shading indicates slope reversal"
    _heading(bias, 4, text)
    bias.margins(y=0.18)
    if not small:
        from matplotlib.lines import Line2D

        keys = [Line2D([], [], color=RED, marker="o", ms=3, mfc="white", mew=0.6, lw=0.8, label="Raw cells")]
        if recon:
            keys.append(Line2D([], [], color=TEAL, lw=0.9, label="Reconstruction"))
        fig.legend(
            handles=keys,
            loc="center",
            bbox_to_anchor=(0.836, 0.511),
            ncol=2,
            handlelength=1.3,
            columnspacing=1,
        )
    bias.title.set_position((0.5, 1))
    return [*axes, profile, bias]

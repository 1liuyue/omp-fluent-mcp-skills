"""Plot audited grid and port summaries as independent single-column figures."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def series_figure(out, name, lines, xlabel, ylabel, legend_top=False):
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    colors = ["#16375B", "#C5500B", "#237B70"]
    styles = ["-", "--", ":"]
    fig, ax = plt.subplots(figsize=(85/25.4, 68/25.4), dpi=150)
    fig.subplots_adjust(left=.212, bottom=.196, right=.95, top=.875 if legend_top else .955)
    records = []
    for i, (label, x, y) in enumerate(lines):
        if not all(type(v) in (int,float) and math.isfinite(v) for v in [*x,*y]):
            raise ValueError("invalid_figure_data")
        # Categorical block numbers share one tick. Dodge the three markers,
        # retaining the actual time blocks in the underlying CSV.
        positions = [v+(i-1)*.18 for v in x] if legend_top else x
        ax.plot(positions, y, label=label, color=colors[i], marker="os^"[i], markersize=4.6,
                ls="none" if legend_top else styles[i], lw=1.1,
                markerfacecolor="white" if i==1 else colors[i], markeredgewidth=.9)
        records.extend((label, a, b) for a,b in zip(x,y,strict=True))
    ax.set(xlabel=xlabel, ylabel=ylabel)
    ax.set_ylim(0, 1.13*max(r[2] for r in records))
    ax.yaxis.set_major_locator(MaxNLocator(5))
    ax.tick_params(direction="in", top=True, right=True, width=.65, length=3)
    ax.grid(axis="y", color="#D5DADE", linewidth=.42)
    ax.set_axisbelow(True)
    if legend_top:
        ax.set_xticks(lines[0][1])
        ax.set_xlim(.5, len(lines[0][1])+.5)
        ax.legend(loc="lower center", bbox_to_anchor=(.5,1.015), ncol=len(lines), frameon=False,
                  handlelength=1.65, handletextpad=.4, columnspacing=1.2, borderaxespad=0)
    else:
        ax.legend(frameon=False, loc="upper left")
    return finish_figure(out, name, fig, ax, records, ["series", xlabel, ylabel])


def finish_figure(out, name, fig, ax, records, headers):
    from matplotlib import pyplot as plt
    import pymupdf
    from PIL import Image

    fig.canvas.draw()
    labels = [*ax.get_xticklabels(), *ax.get_yticklabels(), ax.xaxis.label, ax.yaxis.label,
              *ax.get_legend().get_texts()]
    boxes = [t.get_window_extent() for t in labels if t.get_text() and t.get_visible()
             and fig.bbox.overlaps(t.get_window_extent())]
    if any(b.overlaps(other) for i,b in enumerate(boxes) for other in boxes[:i]):
        raise ValueError("overlapping_figure_text")
    for ext in ("png","pdf","svg"):
        meta = {"CreationDate":None} if ext=="pdf" else ({"Date":None} if ext=="svg" else {})
        fig.savefig(out/(name+"."+ext), dpi=600, metadata=meta)
    plt.close(fig)
    with (out/(name+".csv")).open("w",encoding="utf-8-sig",newline="") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        writer.writerows(records)
    with pymupdf.open(out/(name+".pdf")) as doc:
        page = doc[0]
        width = page.rect.width*25.4/72
        fonts = page.get_fonts()
        spans = [s for b in page.get_text("dict")["blocks"] for line in b.get("lines", []) for s in line["spans"]]
        if (abs(width-85) > .02 or abs(page.rect.height*25.4/72-68) > .02 or not fonts or not spans
                or any(abs(s["size"]-8) > .05 for s in spans)
                or not all(doc.extract_font(f[0])[-1] for f in fonts)
                or not all(page.rect.contains(pymupdf.Rect(block[:4])) for block in page.get_text("blocks"))):
            raise ValueError("invalid_print_layout")
        page.get_pixmap(matrix=pymupdf.Matrix(2.5,2.5)).save(str(out/(name+"-proof.png")))
    with Image.open(out/(name+".png")) as png:
        if (abs(png.width-85*600/25.4)>1 or abs(png.height-68*600/25.4)>1
                or any(abs(axis-600)>.1 for axis in png.info["dpi"])):
            raise ValueError("invalid_print_resolution")
        png.thumbnail((640,520))
        png.save(out/(name+"-color.png"))
        png.convert("L").save(out/(name+"-gray.png"))
    return dict(width_mm=width, fonts=sorted({f[3] for f in fonts}), dpi=600, font_pt=8,
                checked_text_boxes=len(boxes), sha256={name+suffix:digest(out/(name+suffix)) for suffix in
                (".csv", ".pdf", ".png", ".svg", "-color.png", "-gray.png", "-proof.png")})


def print_entry(folder, name, unit, checks):
    from omp_platform.viz.publication import inspect_print

    spec = dict(dpi=600, width_mm=85, font_size_pt=8, font_substitutions=[], export=["pdf","png","svg"])
    qc = inspect_print(folder/(name+".png"), spec)
    entry = dict(figure_id=name, unit=unit, print_qc=qc, checks=checks)
    for ext, key in [("pdf","pdf"), ("png","image"), ("svg","svg")]:
        entry[key+"_rel_path"] = name+"."+ext
        entry[key+"_sha256"] = checks["sha256"][name+"."+ext]
    return entry


def pressure_lines(levels, pressure):
    if not pressure.startswith("drop_pa:") or len(pressure.split(":")) != 3:
        raise ValueError("expected_pressure_drop")
    lines = []
    clock = None
    for row in levels:
        blocks = row["sampling"][pressure]["blocks"]
        if len(blocks) != 5:
            raise ValueError("missing_blocks")
        edges = [blocks[0]["start_s"]] + [item["end_s"] for item in blocks]
        if (any(not math.isfinite(v) for v in edges)
                or any(b["start_s"] != left or b["end_s"] <= left or b["rms"] < 0
                       for b, left in zip(blocks, edges[:-1], strict=True))
                or clock is not None and any(not math.isclose(a, b, abs_tol=1e-12)
                                             for a, b in zip(clock, edges, strict=True))):
            raise ValueError("incompatible_time_blocks")
        clock = edges
        lines.append((f"{row['time_step_s']*1000:g} ms", list(range(1, 6)), [p["rms"] for p in blocks]))
    return lines


def setup_plot(out):
    if any(part.casefold() == "inputs" for part in out.resolve().parts):
        raise ValueError("immutable_inputs")
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import pyplot as plt
    from matplotlib.font_manager import findfont

    out.mkdir(parents=True, exist_ok=False)
    font = "Arial" if any(f.name=="Arial" for f in matplotlib.font_manager.fontManager.ttflist) else "DejaVu Sans"
    findfont(font, fallback_to_default=False)
    plt.rcParams.update({"font.family":font, "font.size":8, "pdf.fonttype":42, "svg.fonttype":"none",
                         "svg.hashsalt":"network-study", "axes.linewidth":.65, "axes.formatter.useoffset":False})


def render(studies, out, pressure):
    if not 1 <= len(studies) <= 3 or len({k for k,_,_ in studies})!=len(studies):
        raise ValueError("one_to_three_unique_studies_required")
    setup_plot(out)
    volumes, manifest = [], dict(inputs=[], figures={}, pressure=pressure, smoothing=False)
    for i,(label, mesh, study) in enumerate(studies, 1):
        grid, data = [json.loads(p.read_bytes()) for p in (mesh,study)]
        if (grid["scope"]!="mesh_preflight_only" or len(grid["levels"])!=3 or len(data["levels"])!=3
                or data["verdict"]!="EVIDENCE-COMPLETE"):
            raise ValueError("missing_grid_or_time_evidence")
        manifest["inputs"].append(dict(label=label, grid=digest(mesh), study=digest(study)))
        volumes.append((label, [r["h_m"]*1000 for r in grid["levels"]],
                        [r["volume_relative_error"]*100 for r in grid["levels"]]))
        lines = pressure_lines(data["levels"], pressure)
        name = "pressure-"+str(i)
        manifest["figures"][name] = series_figure(out, name, lines, "Time block", "Pressure drop RMS (Pa)", True)
    manifest["figures"]["volume"] = series_figure(out, "volume", volumes, "Grid spacing, h (mm)",
                                                  "Relative volume error (%)")
    (out/"manifest.json").write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", nargs=3, action="append", required=True, metavar=("LABEL","GRID","STATS"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pressure", required=True, help="drop_pa:<inlet>:<outlet>")
    args = parser.parse_args()
    if not args.pressure.startswith("drop_pa:"):
        parser.error("Expected a pressure-drop key")
    render([(k,Path(g),Path(s)) for k,g,s in args.study], args.out, args.pressure)

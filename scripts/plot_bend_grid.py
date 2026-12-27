"""Publish geometry error and native skewness from three independently verified bend meshes."""
import argparse
import json
from itertools import product
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
from omp_platform.post.bend_grid import bend_grid_study
from omp_platform.viz.audit import audit_figure_manifest
from omp_platform.viz.publication import inspect_print
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT

if __package__:
    from .plot_network_study import finish_figure, setup_plot
else:
    from plot_network_study import finish_figure, setup_plot


def _annotate(ax, line, rows):
    # Use the renderer at output size. Reject both text collisions and line crossings.
    ax.figure.canvas.draw()
    renderer = ax.figure.canvas.get_renderer()
    curve = line.get_path().transformed(ax.transData)
    legend = ax.get_legend().get_window_extent(renderer)
    lines = [tick.get_path().transformed(tick.get_transform()) for tick in ax.get_ygridlines()]
    options = []
    for label, _, x, y, _ in rows:
        candidates = []
        for dx,dy,ha,va in ((-9,2,"right","bottom"),(-1,9,"center","bottom"),(9,2,"left","bottom"),
                            (-9,-2,"right","top"),(9,-2,"left","top"),(0,-9,"center","top"),
                            (-1,14,"center","bottom"),(0,-14,"center","top")):
            text = ax.annotate(label, (x,y), xytext=(dx,dy), ha=ha, va=va, textcoords="offset points",
                               bbox=dict(facecolor="white",edgecolor="none",pad=.65))
            box = text.get_window_extent(renderer).expanded(1.12,1.35)
            if (ax.bbox.contains(*box.min) and ax.bbox.contains(*box.max)
                    and not box.overlaps(legend) and not curve.intersects_bbox(box, filled=False)):
                candidates.append((text,box,any(t.intersects_bbox(box,filled=False) for t in lines)))
            else:
                text.remove()
        options.append(candidates)
    # A greedy placement can block the third label when all three reported values coincide.
    valid = (choice for choice in product(*options) if not any(
        a[1].overlaps(b[1]) for i,a in enumerate(choice) for b in choice[:i]))
    best = min(valid, key=lambda choice:sum(item[2] for item in choice), default=None)
    if not best:
        raise ValueError("unable_to_place_mesh_label")
    for group,chosen in zip(options,best,strict=True):
        for text,_,_ in group:
            if text is not chosen[0]:
                text.remove()


def _figure(folder, name, levels, values, ylabel, series, unit):
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    rows = [(label,row["cells"],row["h_m"]*1000,value,row["mesh_sha256"])
            for label,row,value in zip(("Coarse","Medium","Fine"),levels,values,strict=True)]
    x = [r[2] for r in rows]
    if min(values) < 0 or max(values) <= 0:
        raise ValueError("nonpositive_mesh_plot_range")
    fig,ax = plt.subplots(figsize=(85/25.4,68/25.4),dpi=600)
    try:
        fig.subplots_adjust(left=.224,bottom=.198,right=.961,top=.945)
        line, = ax.plot(x,values,marker="o",color="#175271",lw=1,ms=4.8,label=series,zorder=3)
        ax.set_ylim(0,max(values)*1.20)
        ax.set_xlim(min(x)*.8,max(x)*1.105)
        ax.set_xticks(x,[f"{v:.4g}" for v in x])
        ax.set(xlabel="Effective cell size, h (mm)",ylabel=ylabel)
        ax.yaxis.set_major_locator(MaxNLocator(5))
        ax.tick_params(direction="in",width=.65,top=True,right=True,length=3)
        ax.grid(axis="y",color="#D5DADE",linewidth=.42)
        ax.set_axisbelow(True)
        ax.legend(frameon=False,loc="upper left",handlelength=1.7,handletextpad=.5)
        _annotate(ax,line,rows)
        checks = finish_figure(folder,name,fig,ax,rows,["level","cells","h_mm",ylabel,"mesh_sha256"])
    finally:
        plt.close(fig)
    spec = dict(dpi=600,width_mm=85,font_size_pt=8,font_substitutions=[],export=["pdf","png","svg"])
    qc = inspect_print(folder/(name+".png"),spec)
    entry = dict(figure_id=name, unit=unit, print_qc=qc, checks=checks)
    for ext,key in [("pdf","pdf"),("png","image"),("svg","svg")]:
        entry[key+"_rel_path"] = name+"."+ext
        entry[key+"_sha256"] = checks["sha256"][name+"."+ext]
    return entry


def render(runs, native, output):
    dest = Path(output).resolve()
    if dest.exists() or any(p.casefold()=="inputs" for p in dest.parts):
        raise ValueError("new_output_outside_inputs_required")
    data = bend_grid_study(runs, native)
    levels = data["levels"]
    manifest = dict(scope=data["scope"], smoothing=False, inputs=[
        {k:r[k] for k in ("run_id","snapshot_sha256","mesh_sha256","native_sha256")} for r in levels])
    dest.parent.mkdir(parents=True,exist_ok=True)
    import matplotlib as mpl
    with TemporaryDirectory(dir=dest.parent) as tmp, mpl.rc_context():
        folder = Path(tmp)/"plots"
        setup_plot(folder)
        manifest["figures"] = [
            _figure(folder,"geometry-volume",levels,[100*r["volume_relative_error"] for r in levels],
                    "Absolute volume error (%)","Chordal mesh","%"),
            _figure(folder,"mesh-skew",levels,[r["quality"]["max_skewness"] for r in levels],
                    "Maximum equiangle skewness","Fluent mesh check","1")]
        path = folder/"figure_manifest.json"
        path.write_text(json.dumps(manifest,indent=2,allow_nan=False),encoding="utf8")
        if audit_figure_manifest(path)["verdict"] != MECHANICAL_MAX_VERDICT.value:
            raise ValueError("bend_figure_integrity")
        folder.rename(dest)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs",type=Path,nargs=3)
    parser.add_argument("--grid-receipts",type=Path,nargs=3,required=True)
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    print(json.dumps(render(args.runs,args.grid_receipts,args.output),indent=2,allow_nan=False))

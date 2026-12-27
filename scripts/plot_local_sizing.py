"""Render paired, independently measured edge sizes and worst tetrahedral quality."""
import argparse
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
from omp_platform.post.local_sizing import assess_pair
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from omp_platform.viz.audit import audit_figure_manifest

if __package__:
    from .plot_network_study import finish_figure, print_entry, setup_plot
else:
    from plot_network_study import finish_figure, print_entry, setup_plot


REGIONS = {"ball":"Ball", "transition":"Transition", "upstream":"Upstream", "downstream":"Downstream"}


def measurements(data, metric):
    key, count, scale = {
        "size": ("edge_median_m","edges",1000),
        "quality": ("min_volume_ratio","centroids",1),
    }[metric]
    for case in ("baseline", "refined"):
        row = data[case]
        for region in REGIONS:
            values = row["regions"][region]
            value = values[key]*scale
            if (type(values[count]) is not int or values[count] <= 0 or type(values[key]) not in (float,int)
                    or not math.isfinite(value) or value <= 0 or metric == "quality" and value > 1):
                raise ValueError("invalid_local_measurement")
            yield case, region, value, values[count], row["mesh_sha256"]


def _plot(folder, data, metric, label, unit):
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    rows = list(measurements(data, metric))
    name = "local-" + metric
    fig, ax = plt.subplots(figsize=(85/25.4,68/25.4), dpi=600)
    try:
        fig.subplots_adjust(left=.29, right=.953, bottom=.204, top=.842)
        ax.set_yticks(range(len(REGIONS)), REGIONS.values())
        ax.set_ylim(len(REGIONS)-.48, -.52)
        for series, shift, marker, color, face in (("baseline",-.145,"o","#164765","#164765"),
                                                   ("refined",.145,"s","#AF471D","white")):
            values = [value for case, _, value, _, _ in rows if case == series]
            ax.plot(values,[i+shift for i in range(len(REGIONS))], linestyle="none", label=series.title(),
                    marker=marker, ms=5, markerfacecolor=face, markeredgewidth=1, color=color)
        ax.set_xlim(0,max(r[2] for r in rows)*1.08)
        ax.xaxis.set_major_locator(MaxNLocator(5,steps=[1,2,2.5,5,10]))
        ax.set_xlabel(label)
        ax.tick_params(direction="in",width=.65,top=True,length=3)
        ax.tick_params(axis="y",length=0,pad=5)
        ax.grid(axis="x",color="#CFD6DB",linewidth=.45)
        ax.set_axisbelow(True)
        ax.legend(loc="lower center",bbox_to_anchor=(.46,1.015),ncol=2,handlelength=1,handletextpad=.5,
                  borderaxespad=0,frameon=False)
        checks = finish_figure(folder,name,fig,ax,rows,["case","region",label,"samples","mesh_sha256"])
    finally:
        plt.close(fig)
    return print_entry(folder,name,unit,checks)


def render(inputs, plan, digest, output):
    dest = Path(output).resolve()
    if dest.exists() or any(p.casefold() == "inputs" for p in dest.parts):
        raise ValueError("new_output_outside_inputs_required")
    data = assess_pair(inputs,plan,digest)
    manifest = dict(scope=data["scope"], smoothing=False, plan_sha256=digest, step_sha256=data["step_sha256"],
                    inputs=[{k:data[n][k] for k in ("snapshot_sha256","mesh_sha256","native_sha256")}
                            for n in ("baseline","refined")])
    dest.parent.mkdir(parents=True,exist_ok=True)
    import matplotlib as mpl
    with TemporaryDirectory(dir=dest.parent) as tmp, mpl.rc_context():
        folder = Path(tmp)/"plots"
        setup_plot(folder)
        manifest["figures"] = [
            _plot(folder,data,"size","Median edge length (mm)","mm"),
            _plot(folder,data,"quality","Minimum tetrahedral volume ratio","1")]
        path = folder/"figure_manifest.json"
        path.write_text(json.dumps(manifest,indent=2,allow_nan=False),encoding="utf8")
        if audit_figure_manifest(path)["verdict"] != MECHANICAL_MAX_VERDICT.value:
            raise ValueError("local_figure_integrity")
        folder.rename(dest)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    for option in ("--baseline","--refined"):
        parser.add_argument(option,type=Path,nargs=3,required=True,metavar=("RUN","PREVIEW","FOLDER"))
    parser.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    print(json.dumps(render([args.baseline,args.refined],args.plan,args.plan_sha256,args.output),allow_nan=False))

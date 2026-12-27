"""Replay three committed Runs to publish time-step sensitivity and half-window drift separately."""
import argparse
import json
import math
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
from omp_platform.post.transient_flow import _differences, time_step_study
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from omp_platform.viz.audit import audit_figure_manifest

if __package__:
    from .plot_network_study import finish_figure, print_entry, setup_plot
    from .plot_transient_controls import _plot
else:
    from plot_network_study import finish_figure, print_entry, setup_plot
    from plot_transient_controls import _plot


def _maxima(report, *, halves):
    levels = report["levels"]
    names = report["rms_responses"]
    if (len(levels) != 3 or len(report["comparisons"]) != 3 or not names or
            len({r["requested_cores"] for r in levels}) != 1 or
            any(type(r["requested_cores"]) is not int or r["requested_cores"] < 1 or
                r["unconverged_steps"] or not r["sufficient_duration"] for r in levels)):
        raise ValueError("need_three_matched_time_levels")
    changes = []
    if halves:
        for row in levels:
            d = row["drift"] | row["split_drift"]
            delta = _differences(*({k: dict(mean=d[k][i+"_half_mean"], rms=d[k][i+"_half_rms"])
                                    for k in names} for i in ("first","second")))
            if any(delta[k]["rms_relative"] != row["half_rms_relative"][k] for k in names):
                raise ValueError("changed_half_rms")
            changes.append((row["run_id"], delta))
    else:
        for pair, (i,j) in zip(report["comparisons"], ((0,1), (0,2), (1,2)), strict=True):
            a, b = levels[i], levels[j]
            delta = _differences(a["metrics"], b["metrics"])
            if pair["runs"] != [a["run_id"], b["run_id"]] or pair["differences"] != delta:
                raise ValueError("changed_time_step_pair")
            changes.append((" / ".join(pair["runs"]), delta))
    rows = []
    for key, label in (("drop_pa","Pressure drop"), ("mass_flow_kg_s","Mass flow"), ("split","Flow split")):
        group = [k for k in names if k.startswith(key+":")]
        if not group:
            continue
        pair = []
        for metric in ("mean", "rms_relative"):
            candidates = [(delta[k][metric], source+" | "+k) for source,delta in changes for k in group]
            if any(v is None for v,_ in candidates):
                raise ValueError("unresolved_relative_scale")
            value, winner = max(candidates)
            pair.append((100*value, winner))
        rows.append((label, key, pair))
    return rows


def _variance_rows(report, response):
    if response not in report["rms_responses"]:
        raise ValueError("unregistered_window_response")
    blocks = None
    rows = []
    for level in report["levels"]:
        proof = level["sampling"][response]["variance_partition"]["blocks"]
        samples = proof["parts"]
        times = [(b["start_s"],b["end_s"]) for b in samples]
        if len(samples) != 5 or (blocks is not None and any(
                not math.isclose(x, y, rel_tol=1.e-10, abs_tol=1.e-12)
                for left, right in zip(blocks,times,strict=True) for x,y in zip(left,right,strict=True))):
            raise ValueError("inconsistent_time_blocks")
        blocks = times
        mean = level["metrics"][response]["mean"]
        variance = level["metrics"][response]["rms"]**2
        if (not variance > 0 or proof["between_fraction"] is None
                or not math.isclose(proof["total_variance"],variance,rel_tol=1.e-10)):
            raise ValueError("unresolved_variance")
        within, between = 0., 0.
        for i, b in enumerate(samples):
            delta = b["mean"] - mean
            if (b["rms"] < 0 or not math.isclose(b["weight"], .2, rel_tol=1.e-10)
                    or b["start_s"] >= b["end_s"] or i and b["start_s"] != samples[i-1]["end_s"]
                    or not math.isclose(b["rms"]**2,b["within_variance"],rel_tol=1.e-10)
                    or not math.isclose(abs(delta),math.sqrt(b["between_variance"]),rel_tol=1.e-10,
                                        abs_tol=4*math.ulp(mean))):
                raise ValueError("inconsistent_variance_block")
            within += b["weight"]*b["within_variance"]
            between += b["weight"]*b["between_variance"]
            rows.append([level["run_id"],response,level["time_step_s"],i+1,*times[i],
                         b["mean"],mean,delta,b["rms"],level["time_history_sha256"]])
        if (not math.isclose(within+between,variance,rel_tol=1.e-10)
                or not math.isclose(between/variance,proof["between_fraction"],rel_tol=1.e-10)):
            raise ValueError("inconsistent_variance_total")
    return rows


def _variance_figure(folder, report, response, *, rms):
    from matplotlib import pyplot as plt
    from matplotlib.ticker import MaxNLocator

    rows = _variance_rows(report,response)
    label, unit = {"split":("Flow split","1"), "drop_pa":("Pressure drop","Pa"),
                   "mass_flow_kg_s":("Mass flow","kg/s")}[response.split(":")[0]]
    name = "block-rms" if rms else "block-mean"
    column = 9 if rms else 8
    fig, ax = plt.subplots(figsize=(85/25.4,68/25.4),dpi=600)
    fig.subplots_adjust(left=.238,bottom=.2,right=.964,top=.824)
    if not rms:
        ax.axhline(0,color="#747B80",lw=.65,ls="--")
    for i,(shape,color,face) in enumerate((("o","#144769","#144769"),("s","#AD4118","white"),
                                           ("^","#222222","white"))):
        group = rows[5*i:5*i+5]
        ax.plot([r[3]+(i-1)*.21 for r in group], [r[column] for r in group],
                marker=shape,ms=4.2, mew=.85, mfc=face, color=color, ls="none",
                label=f"{1000*group[0][2]:g} ms")
    ax.set_xlim(.49,5.51)
    largest = max(abs(r[column]) for r in rows)
    if largest == 0:
        raise ValueError("unresolved_block_scale")
    ax.set_ylim(0 if rms else -1.15*largest,1.14*largest)
    ax.set_xticks(range(1,6))
    ax.yaxis.set_major_locator(MaxNLocator(5,symmetric=not rms))
    ax.set_xlabel("Time block")
    ax.set_ylabel(label+(" RMS" if rms else " deviation")+(" ("+unit+")" if unit != "1" else ""))
    ax.grid(axis="y",color="#CDD3D6",lw=.38)
    ax.set_axisbelow(True)
    ax.tick_params(direction="in",top=True,right=True,width=.65,length=3)
    ax.legend(frameon=False,ncol=3,numpoints=1,loc="lower center",bbox_to_anchor=(.38,1.03),
              borderaxespad=0,handlelength=1,handletextpad=.3,columnspacing=.75)
    checks = finish_figure(folder,name,fig,ax,rows,["run_id","metric","step_s","block","start_s","end_s",
                                                   "block_mean","full_mean","deviation","block_rms","history_sha256"])
    return print_entry(folder,name,unit,checks)


def render(runs, output, *, window_response=None):
    dest = Path(output).resolve()
    if dest.exists() or any(p.casefold() == "inputs" for p in dest.parts):
        raise ValueError("new_output_outside_inputs_required")
    report = time_step_study(runs)
    groups = [("time-step", "Max. change across time steps (%)", _maxima(report, halves=False)),
              ("half-window", "Max. change between half-windows (%)", _maxima(report, halves=True))]
    manifest = dict(scope="time_step_and_half_window_diagnostics", smoothing=False,
                    rms_blockers=report["rms_blockers"], relative_tolerance=report["relative_tolerance"],
                    inputs=[{k:r[k] for k in ("run_id","snapshot_sha256","receipt_sha256","time_history_sha256",
                                               "requested_cores","time_step_s")} for r in report["levels"]],
                    figures=[])
    import matplotlib as mpl
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp, mpl.rc_context():
        folder = Path(tmp)/"plots"
        setup_plot(folder)
        from matplotlib import pyplot as plt
        before = set(plt.get_fignums())
        try:
            for name, label, rows in groups:
                checks = _plot(folder, name, rows, 100*report["relative_tolerance"],
                               xlabel=label, annotate_limit=True)
                manifest["figures"].append(print_entry(folder, name, "%", checks))
            if window_response is not None:
                manifest["window_response"] = window_response
                for rms in (False,True):
                    manifest["figures"].append(_variance_figure(folder,report,window_response,rms=rms))
        finally:
            for num in set(plt.get_fignums()) - before:
                plt.close(num)
        path = folder/"figure_manifest.json"
        path.write_text(json.dumps(manifest, indent=2, allow_nan=False), encoding="utf8")
        if audit_figure_manifest(path)["verdict"] != MECHANICAL_MAX_VERDICT.value:
            raise ValueError("time_refinement_figure_integrity")
        folder.rename(dest)
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", type=Path, nargs=3)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--window-response",help="Draw deviations of block means and within-block RMS separately")
    args = parser.parse_args()
    print(json.dumps(render(args.runs,args.output,window_response=args.window_response),indent=2,allow_nan=False))

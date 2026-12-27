"""Replay three committed Runs to publish time-step sensitivity and half-window drift separately."""
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"src"))
from omp_platform.post.transient_flow import _differences, time_step_study
from omp_platform.verdicts import MECHANICAL_MAX_VERDICT
from omp_platform.viz.audit import audit_figure_manifest

if __package__:
    from .plot_network_study import print_entry, setup_plot
    from .plot_transient_controls import _plot
else:
    from plot_network_study import print_entry, setup_plot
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


def render(runs, output):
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
    args = parser.parse_args()
    print(json.dumps(render(args.runs,args.output), indent=2, allow_nan=False))

"""Offline replay of committed network runs. No solver write or human verdict."""
from __future__ import annotations

from pathlib import Path
import math

from ..studies.workflow import canonical, digest, match_seed
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .network_flow import _compare, _observe
from .transient_flow import time_step_study


_COMPLETE = MECHANICAL_MAX_VERDICT.value
_UNKNOWN = Verdict.UNKNOWN.value


def worst(clock, names, metric):
    """Use the same scale as the pairwise study and retain the winning pair and station."""
    results = [(pair["differences"][key][metric], key, pair["runs"])
               for pair in clock["comparisons"] for key in names]
    if not results:
        raise ValueError("no_comparable_responses")
    missing = sorted({key for value,key,_ in results if value is None})
    if missing:
        return dict(change=None, unresolved=missing)
    if any(type(x) not in (float,int) or not math.isfinite(x) or x < 0 for x,_,_ in results):
        raise ValueError("invalid_response_change")
    value, key, pair = max(results)
    return dict(change=value, response=key, runs=pair)


def summarize(plan, steady, clock):
    seed = match_seed(plan["restart"], steady["levels"])
    if (clock["source_sha256"],clock["data_sha256"]) != (
            plan["restart"]["cas_sha256"],plan["restart"]["dat_sha256"]):
        raise ValueError("different_transient_initial_fields")
    for key, actual in (("steady",steady), ("transient",clock)):
        if len(actual["levels"]) != 3 or len(plan[key]) != 3:
            raise ValueError("three_workflow_levels_required")
        for frozen, row in zip(plan[key], actual["levels"], strict=True):
            if (any(frozen[k] != row[k] for k in ("run_id","snapshot_sha256"))
                    or row["requested_cores"] != frozen["limits"]["max_cores"]):
                raise ValueError("replay_changed_since_planning")
    grouped = {}
    for key, point in steady["quantities"].items():
        group = key.split(":")[0]
        grouped.setdefault(group, []).append(point["medium_fine_change"])
    changes = {key:None if None in values else max(values) for key,values in grouped.items()}
    names = clock["rms_responses"]
    groups = {}
    for kind in ("drop_pa", "mass_flow_kg_s", "split"):
        members = [k for k in names if k.startswith(kind+":")]
        if members:
            groups[kind] = worst(clock, members, "rms_relative")
    unresolved = {}
    for row in clock["levels"]:
        unresolved[row["run_id"]] = {k:v["blockers"] for k,v in row["sampling"].items()
                                     if v["blockers"] or not (v["mean_resolved"] and v["rms_resolved"])}
    if any(type(row["relative_imbalance"]) not in (float,int)
           or not math.isfinite(row["relative_imbalance"]) or row["relative_imbalance"] < 0
           for row in steady["levels"]):
        raise ValueError("invalid_balance")
    mass = max(row["relative_imbalance"] for row in steady["levels"])
    gates = dict(steady_mass=Verdict.FAIL.value if mass > .001 else _COMPLETE,
                 grid=steady["grid_independence"], time=clock["verdict"],
                 relative_rms=clock["rms_relative_verdict"], long_window=clock["long_window_verdict"])
    return dict(scope="numerical_diagnostics", role=plan["role"], seed_run_id=seed,
                verified_steady_stops=sum(r["stop"] == "converged" for r in steady["levels"]),
                max_mass_imbalance=mass, medium_fine_terminal_changes=changes,
                qualified_grid_quantities=sum(x["verdict"] == _COMPLETE for x in steady["quantities"].values()),
                grid_quantities=len(steady["quantities"]), max_mean=worst(clock,names,"mean"),
                max_rms=worst(clock,names,"rms_relative"), rms_by_quantity=groups,
                rms_blockers=clock["rms_blockers"], unresolved_sampling=unresolved, gates=gates,
                numerical_evidence_complete=all(v == _COMPLETE for v in gates.values()),
                physical_verdict=_UNKNOWN)


def replay(prepared):
    plan = prepared.plan
    if len(prepared.clocks) != 3:
        raise ValueError("three_time_levels_required_for_review")
    rows = [_observe(level, run, transition=True)
            for level, run in zip(prepared.levels,prepared.steady,strict=True)]
    match_seed(plan["restart"], rows)
    steady = _compare(rows, plan["mesh_preflight"]["ratios"])
    clock = time_step_study(prepared.clocks,include_window=True)
    return dict(steady=steady, transient=clock, summary=summarize(plan,steady,clock))


def plot_rows(plan, evidence):
    from ..viz.network_plots import block_lines

    levels = plan["mesh_preflight"]["levels"]
    volume = [("CAD volume", [r["h_m"]*1000 for r in levels],
               [r["volume_relative_error"]*100 for r in levels])]
    yield "volume", "volume_relative_error", "%", volume, "Grid spacing, h (mm)", "Volume error (%)", False
    labels = {"drop_pa": ("pressure","Pressure drop RMS (Pa)","Pa",1.),
              "mass_flow_kg_s": ("mass-flow","Mass flow RMS (mg/s)","mg/s",1.e6),
              "split": ("flow-split","Flow split RMS (%)","%",100.)}
    clock = evidence["transient"]
    for group, row in sorted(evidence["summary"]["rms_by_quantity"].items()):
        if row["change"] is None:
            continue
        name, label, unit, scale = labels[group]
        lines = [(tag,x,[scale*v for v in y])
                 for tag,x,y in block_lines(clock["levels"], row["response"])]
        yield name, row["response"], unit, lines, "Time block", label, True


def figures(folder: Path, plan, evidence):
    import matplotlib as mpl
    from ..viz.audit import audit_figure_manifest
    from ..viz.network_plots import print_entry, series_figure, setup_plot

    rows = []
    with mpl.rc_context():
        setup_plot(folder)
        from matplotlib import pyplot as plt
        before = set(plt.get_fignums())
        try:
            for name,key,unit,lines,xlabel,ylabel,top in plot_rows(plan,evidence):
                qc = series_figure(folder,name,lines,xlabel,ylabel,top)
                entry = print_entry(folder,name,unit,qc)
                rows.append(dict(entry,response=key))
        finally:
            for figure in set(plt.get_fignums()) - before:
                plt.close(figure)
    manifest = dict(scope="workflow_review", plan_sha256=digest(plan), evidence_sha256=digest(evidence),
                    smoothing=False, figures=rows)
    path = folder/"figure_manifest.json"
    path.write_bytes(canonical(manifest))
    if audit_figure_manifest(path)["verdict"] != _COMPLETE:
        raise ValueError("invalid_workflow_figures")
    return manifest

"""Verified three-grid steady review, independent of the optional time study."""
from __future__ import annotations

import csv
import math

from ..studies.workflow import canonical, digest
from ..verdicts import MECHANICAL_MAX_VERDICT, Verdict
from .network_flow import _compare, _observe
from .workflow_markdown import _pct


def replay_steady(prepared):
    if prepared.clocks or prepared.plan["trial"] is not None:
        raise ValueError("steady_only_index_required")
    rows = [_observe(level, run, transition=True)
            for level,run in zip(prepared.levels,prepared.steady,strict=True)]
    steady = _compare(rows,prepared.plan["mesh_preflight"]["ratios"])
    for row,config in zip(rows,prepared.plan["steady"],strict=True):
        if (any(row[k] != config[k] for k in ("run_id","snapshot_sha256"))
                or row["requested_cores"] != config["limits"]["max_cores"]):
            raise ValueError("steady_solution_changed")
    complete = sum(q["verdict"] == MECHANICAL_MAX_VERDICT.value for q in steady["quantities"].values())
    summary = dict(scope="steady_only", grid=steady["grid_independence"],
                   monitored_stops=sum(r["stop"] == "converged" for r in rows),
                   qualified_quantities=complete, total_quantities=len(steady["quantities"]),
                   max_mass_imbalance=max(r["relative_imbalance"] for r in rows),
                   time=Verdict.UNKNOWN.value, experiment="not_compared",physical_verdict=Verdict.UNKNOWN.value)
    return dict(steady=steady, transient=dict(levels=[]), summary=summary)


def responses(steady):
    """Select the largest relative medium/fine change in each family. Report all endpoints separately."""
    groups = {}
    for key,item in sorted(steady["quantities"].items()):
        kind = key.split(":")[0]
        change = item["medium_fine_change"]
        if change is None:
            continue
        if type(change) not in (int,float) or not math.isfinite(change) or change < 0:
            raise ValueError("invalid_terminal_change")
        if kind not in groups or change > groups[kind][0]:
            groups[kind] = (change,key)
    return {k:point[1] for k,point in groups.items()}


def _columns(steady):
    names = dict(drop_pa=("pressure","Terminal pressure drop (Pa)","Pa",1.),
                 split=("split","Terminal flow split (%)","%",100.),
                 discharge_kg_s=("discharge","Terminal mass flow (kg/s)","kg/s",1.))
    for kind,key in responses(steady).items():
        name,label,unit,scale = names[kind]
        values = [r["terminal"][key] for r in steady["levels"]]
        if values != steady["quantities"][key]["terminal_values"]:
            raise ValueError("terminal_values_changed")
        yield name,label,unit,key,[scale*v for v in values],None
    yield "wall","Wall y+ (95th percentile)","1","y_plus.p95",[r["y_plus"]["p95"] for r in steady["levels"]],1.
    yield "mass","Mass imbalance (%)","%","relative_imbalance",[
        100*r["relative_imbalance"] for r in steady["levels"]],.1


def _log_label(value, lower):
    if lower < 1.e-5:
        return f"{value:.0e}"
    return f"{value:.5f}".rstrip("0").rstrip(".")


def _chart(folder, name, ylabel, records, limit):
    from matplotlib import pyplot as plt
    from matplotlib.ticker import FuncFormatter, LogLocator, MaxNLocator, NullFormatter
    from ..viz.network_plots import finish_figure

    if (len(records) != 3 or any(type(x) not in (float,int) or not math.isfinite(x)
                                for r in records for x in r[1:3])
            or any(r[3] not in ("converged","iteration_limit") for r in records)):
        raise ValueError("invalid_steady_figure_points")
    fig,ax = plt.subplots(figsize=(85/25.4,68/25.4),dpi=150)
    fig.subplots_adjust(left=.23,bottom=.195,right=.95,top=.85)
    for stop,marker,fill,color,label in (
            ("converged","s","#16375B","#16375B","Converged"),
            ("iteration_limit","o","white","#B4430C","Iteration limit")):
        pts = [(r[1],r[2]) for r in records if r[3] == stop]
        if pts:
            x,y = zip(*pts,strict=True)
            ax.plot(x,y,ls="none",color=color,marker=marker,ms=5.6,mfc=fill,mew=1.1,label=label)
    if limit is not None:
        ax.axhline(limit,color="#545C61",lw=.9,ls="--",label="Limit")
    values = [r[2] for r in records] + ([limit] if limit is not None else [])
    lo,hi = min(values),max(values)
    pad = max((hi-lo)*.18, max(abs(hi),abs(lo))*.012)
    if pad == 0:
        raise ValueError("no_resolved_plot_scale")
    logarithmic = name == "mass" and lo > 0 and hi/lo >= 50
    if logarithmic:
        ax.set_yscale("log")
        ax.set_ylim(lo/2,hi*2)
        ax.yaxis.set_major_locator(LogLocator(base=10,numticks=6))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda x,_: _log_label(x,lo)))
        ax.yaxis.set_minor_formatter(NullFormatter())
    else:
        ax.set_ylim(lo-pad,hi+pad)
        ax.yaxis.set_major_locator(MaxNLocator(5,prune="both"))
    ax.margins(x=.10)
    ax.set(xlabel="Grid spacing, h (mm)",ylabel=ylabel)
    ax.tick_params(direction="in",top=True,right=True,width=.65,length=3)
    ax.xaxis.set_major_locator(MaxNLocator(5,prune="both"))
    ax.set_axisbelow(True)
    ax.grid(axis="y",color="#D5DADE",linewidth=.42)
    ax.legend(loc="lower center",bbox_to_anchor=(.5,1.035),ncol=3,frameon=False,
              handlelength=1.15,handletextpad=.35,columnspacing=.9,borderaxespad=0)
    headers = ["run_id","h_mm",ylabel,"stop"]
    checks = finish_figure(folder,name,fig,ax,records,headers)
    with (folder/(name+".csv")).open(encoding="utf-8-sig",newline="") as f:
        reader = csv.reader(f)
        if next(reader) != headers or [(r,float(h),float(v),s) for r,h,v,s in reader] != records:
            raise ValueError("steady_figure_data_changed")
    return dict(checks,y_scale="log" if logarithmic else "linear")


def figures(folder,plan,evidence):
    import matplotlib as mpl
    from ..viz.audit import audit_figure_manifest
    from ..viz.network_plots import print_entry, setup_plot

    steady = evidence["steady"]
    grids = plan["mesh_preflight"]["levels"]
    entries = []
    with mpl.rc_context():
        setup_plot(folder)
        from matplotlib import pyplot as plt
        before = set(plt.get_fignums())
        try:
            for name,label,unit,key,values,limit in _columns(steady):
                points = [(r["run_id"],m["h_m"]*1000,v,r["stop"])
                          for r,m,v in zip(steady["levels"],grids,values,strict=True)]
                qc = _chart(folder,name,label,points,limit)
                entries.append(dict(print_entry(folder,name,unit,qc),response=key,threshold=limit))
        finally:
            for figure in set(plt.get_fignums()) - before:
                plt.close(figure)
    manifest = dict(scope="terminal_steady_diagnostics",plan_sha256=digest(plan),evidence_sha256=digest(evidence),
                    figures=entries,smoothing=False)
    path = folder/"figure_manifest.json"
    path.write_bytes(canonical(manifest))
    if audit_figure_manifest(path)["verdict"] != MECHANICAL_MAX_VERDICT.value:
        raise ValueError("invalid_steady_figures")
    return manifest


def markdown(plan,evidence,plots):
    steady = evidence["steady"]
    s = evidence["summary"]
    lines = [
        "# 三档稳态网格复审", "",
        f"工况用途为 `{plan['role']}`。联合停止通过 {s['monitored_stops']}/3，"
        f"网格验收通过 {s['qualified_quantities']}/{s['total_quantities']} 项。"
        f"网格无关性为 `{s['grid']}`，物理裁决为 `{s['physical_verdict']}`。"
        "本次只评价稳态终解，未评分瞬态统计或独立实验。", "",
        f"计划 SHA-256 为 `{digest(plan)}`。几何 STEP SHA-256 为 `{plan['geometry']['step_sha256']}`。", "",
        "|Run|单元数|请求核数|迭代数|停止原因|质量不平衡|壁面 y⁺ P95|回流警告批数|",
        "|---|---:|---:|---:|---|---:|---:|---:|"]
    for r in steady["levels"]:
        lines.append(f"|{r['run_id']}|{r['cells']}|{r['requested_cores']}|{r['iterations']}|"
                     f"{r['stop']}|{_pct(r['relative_imbalance'])}|{r['y_plus']['p95']:.6g}|{r['reversal_warnings']}|")
    lines += ["","## 终值和网格判据","",
              "压降用 Pa，净排出质量流量用 kg/s，分流比为无量纲小数。"
              "相对差以细档绝对值为分母。未收敛的终值仅用于诊断。", "",
              "|响应|粗|中|细|中细相对差|细档 GCI|判据|阻断项|","|---|---:|---:|---:|---:|---:|---|---|"]
    for key,q in sorted(steady["quantities"].items()):
        values = "|".join(f"{v:.7g}" for v in q["terminal_values"])
        gci = (q["gci"] or {}).get("gci_fine_pct")
        report = "未定" if gci is None else f"{gci:.6g}%"
        lines.append(f"|`{key}`|{values}|{_pct(q['medium_fine_change'])}|{report}|{q['verdict']}|"
                     f"{', '.join(q['blockers']) or '无'}|")
    lines += ["","## 后续诊断",""]
    for r in steady["levels"]:
        lines.append(f"- `{r['run_id']}` 建议 `{r['transition_review']['action']}`。"
                     f"终解回执 SHA-256 为 `{r['receipt_sha256']}`。")
    lines += ["","## 独立图件","",
              "响应图按各类已定义的中细相对差最大者选取，相同时按响应名排序。横坐标为单元平均体积的立方根。"
              "符号仅表示联合停止状态，警告和迭代散差另行核查。", ""]
    for item in plots["figures"]:
        name = item["figure_id"]
        axis = "纵轴使用对数刻度。" if item["checks"]["y_scale"] == "log" else ""
        lines.append(f"- [{name}](figures/{name}.pdf) 和[数据](figures/{name}.csv)对应 `{item['response']}`。{axis}")
    return "\n".join(lines)+"\n"

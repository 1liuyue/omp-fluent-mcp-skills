"""Render a reproducible Chinese review from a bound campaign, including failed gates."""
from __future__ import annotations

from ..studies.workflow import digest


def _pct(value):
    return "未定" if value is None else f"{100*value:.6g}%"


def _peak(item):
    if item["change"] is None:
        return "相对尺度未定"
    return f"{_pct(item['change'])}，对应 `{item['response']}`，配对 `{' / '.join(item['runs'])}`"


def markdown(plan, evidence, reference, manifest):
    steady = evidence["steady"]
    clock = evidence["transient"]
    stats = evidence["summary"]
    gates = stats["gates"]
    geometry = plan["geometry"]
    lines = [
        "# 三维内流数值复审", "",
        f"用途为 `{plan['role']}`。稳态三档中 {stats['verified_steady_stops']} 档达到联合停止条件。"
        f"网格无关性为 `{gates['grid']}`，长窗统计为 `{gates['long_window']}`。物理裁决为 `{stats['physical_verdict']}`。",
        "",
        "## 任务与工况", "",
        f"三维流体域体积 {geometry['volume_m3']:.8g} m³，共 {len(geometry['ports'])} 个流动端口。"
        f"采用 `{plan['physics']['turbulence']}`，求解器为 `{plan['physics']['solver']}`。"
        "边界绑定、流体属性与空间离散在稳态转瞬态时保持一致。",
        "",
        f"- 冻结需求 SHA-256 为 `{plan['prompt_sha256']}`。",
        f"- 几何 STEP SHA-256 为 `{geometry['step_sha256']}`。",
        f"- 复审计划 SHA-256 为 `{digest(plan)}`。", "",
        "## 空间离散与稳态诊断", "",
        "|Run|单元数|请求核数|停止状态|质量不平衡|壁面 y⁺ P95|警告批次|后续检查|",
        "|---|---:|---:|---|---:|---:|---:|---|"]
    for r in steady["levels"]:
        lines.append(f"|{r['run_id']}|{r['cells']:,}|{r['requested_cores']}|{r['stop']}|"
                     f"{_pct(r['relative_imbalance'])}|{r['y_plus']['p95']:.4g}|{r['reversal_warnings']}|"
                     f"{r['transition_review']['action']}|")
    lines += ["", f"最大质量不平衡 {_pct(stats['max_mass_imbalance'])}，以 0.1% 核查。"
              f"流动网格判据通过 {stats['qualified_grid_quantities']}/{stats['grid_quantities']} 项。"
              "几何体积收敛只描述网格对流体域的逼近。终值差含迭代误差。", "",
              "|工程量|中细档终值最大相对差|","|---|---:|"]
    lines += [f"|{k}|{_pct(v)}|" for k,v in sorted(stats["medium_fine_terminal_changes"].items())]
    lines += ["","## 瞬态与统计", "",
              f"初场唯一匹配稳态 Run `{stats['seed_run_id']}` 的 CAS、DAT 和单元数。"
              "各步长按相同物理采样时刻比较。表内统计量采用舍弃初段后的时间窗。", "",
              "|Run|步长 (ms)|请求核数|样本数|统计时长 (s)|未充分采样的响应数|回流警告批次|最大出口回流 (kg/s)|",
              "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for r in clock["levels"]:
        lines.append(f"|{r['run_id']}|{1000*r['time_step_s']:.7g}|{r['requested_cores']}|"
                     f"{r['active_samples']}|{r['observed_span_s']:.7g}|{len(stats['unresolved_sampling'][r['run_id']])}|"
                     f"{r['reversal_batches']}/{len(r['samples_s'])}|{max(r['terminal_backflow_kg_s'].values()):.6g}|")
    lines += ["", "回流警告统计覆盖整个求解过程，包括舍弃的初段。最大出口回流取终态各出口流入域内的质量流量最大值。"
              "局部回流可能与整体净流出同时出现，需单独检查出口位置和边界条件。"]
    lines += ["", f"- 各响应均值最大差为 {_peak(stats['max_mean'])}。",
              f"- 脉动 RMS 最大相对差为 {_peak(stats['max_rms'])}。",
              f"- 以均值归一化的时间步判据为 `{gates['time']}`。以两档较大 RMS 为分母的相对判据为 "
              f"`{gates['relative_rms']}`，限值 {_pct(clock['relative_tolerance'])}。",
              "", "统计窗原值按步长从大到小保存在[第一档](window-1.csv)、[第二档](window-2.csv)、"
              "[第三档](window-3.csv)。时间以秒计，压降以 Pa 计，质量流量以 kg/s 计且流入为正，分流比按逐时刻净流出量计算。"
              "自相关、有效样本数、分块结果和未通过的判据见[原始复核表](evidence.json)。",
              "", "## 独立实验与图件", "", f"本次实验状态为 `{reference['status']}`。"
              "未登记或未揭盲的工况不计为完成对照。实验偏差与工程容差、实测误差分别核对。", ""]
    if reference["compared"]:
        lines += ["|测量项|绝对差|单位|工程容差内|实测误差内|","|---|---:|---|---|---|"]
        for name, row in sorted(reference["score"]["points"].items()):
            lines.append(f"|{name}|{row['absolute_error']:.6g}|{row['unit']}|"
                         f"{row['within_tolerance']}|{row['within_reported_error']}|")
        lines.append("")
    lines += ["各响应组按三档间相对 RMS 差最大的端口选图，展示五个时间块的块内脉动。"
              "点的横向偏移仅用于区分步长。分流比图的百分数表示分流比的波动幅度。", ""]
    for entry in manifest["figures"]:
        key = entry["figure_id"]
        lines.append(f"- [独立图 {key}](figures/{key}.pdf) 与 [数据](figures/{key}.csv) 对应 `{entry['response']}`。")
    lines += ["","## 复现", "",
              "保留同一环境、输入文件、Run 台账和终解。以外部保存的计划摘要与清单摘要执行 "
              "`omp-fluent workflow verify`。重放会重新验证冻结输入、事务和面场，复算数值并重绘图件。"
              "本文件仅为离线复审记录，正式交付和物理签发仍按原权限流程办理。"]
    return "\n".join(lines)+"\n"

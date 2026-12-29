---
id: omp-public/concepts/convergence-and-conservation
aliases: [收敛判据, 质量守恒, 热量守恒, 能量守恒, 通量平衡, mass balance]
kind: concept
title: 如何联合判断收敛、质量守恒与能量平衡
stage: [L3, L4]
tags: [convergence, residuals, mass-balance, energy-balance, monitors]
summary: 将所有启用方程的残差、质量与组分收支、能量平衡和目标量稳定性一起审查。统一通量正负号与归一化基准，区分稳态和瞬态。
applies_to: [all]
---

# 如何联合判断收敛、质量守恒与能量平衡

先核对本次冻结规格中的残差阈值、通量容差、监控量与统计窗口。区分“达到最大迭代数”和“满足停止条件”。未启用项记 `N/A`，必需证据缺失记 `UNKNOWN`，非有限数不能当作零或达标。

## 控制体收支

令所有边界质量流率以向外为正，控制体内质量为 $M$，净质量源 $\dot m_s$ 以生成为正。质量平衡应满足

$$
\frac{\mathrm d M}{\mathrm d t}+\sum_b\dot m_b-\dot m_s=0
$$

稳态、无源且存在入口时，可取总流入量的正值作分母。令 $m_{\mathrm{in}}$ 和 $m_{\mathrm{out}}$ 分别为流入、流出质量流率的非负大小，则相对失衡为

$$
\epsilon_m=\frac{\lvert m_{\mathrm{out}}-m_{\mathrm{in}}\rvert}{m_{\mathrm{in}}}
$$

例如 0.001 对应 0.1%。报告实际采用的分母和单位。回流面按通量方向拆分。封闭域或分母近零时另选有物理意义的参考量或报告绝对失衡。不能用极小常数制造达标结果。

- 组分收支还要计入扩散、注入和反应源。小流量示踪组分用相应组分尺度核查，不能被总流量掩盖。
- 启用能量方程时按相同控制体核对进出能流、壁面传热、功、体源与储能变化。先检查报告已包含哪些项，防止重复计入。共轭传热另查[耦合壁两侧热流和温跳](thermal-wall-interface.md)。温度稳定不足以证明能量闭合。

## 迭代与时间统计

按[逐方程残差判据](residual-convergence-criteria.md)核对缩放与阈值，参照[监控量选取](../heuristics/convergence-monitor-selection.md)和[稳定窗口](../heuristics/convergence-stability-window.md)审查工程量。联合检查连续通过后再停止。若残差率先达标，检查[假收敛风险](../heuristics/false-convergence-diagnosis.md)。

1. 检查[连续性残差](continuity-residual-scaling.md)及其他启用方程，核对残差定义、趋势和最终离散格式。
2. 检查压降、流量、热流或浓度等目标量在事先约定窗口内的漂移和波动。检查[压力基准和出口回流](pressure-boundaries.md)、质量分数等物理合理性。
3. [瞬态](transient-convergence.md)还需检查每步内迭代、时间步敏感性、初场影响和统计收敛。周期性问题按完整周期比较。

---
id: omp-public/concepts/continuity-residual-scaling
aliases: [连续性残差, 连续性方程残差, continuity residual]
kind: concept
title: Fluent 连续性残差的定义、缩放与诊断
stage: [L3, L4]
tags: [residuals, continuity, scaling, global-scaling, local-scaling, convergence, fluent]
summary: 压力基求解器对各单元质量失衡取绝对值后求和。全局缩放参考前五次迭代的最大绝对值。区分全局缩放、局部缩放和额外归一化，再核对边界通量与监控量。
applies_to: [all]
---

# Fluent 连续性残差的定义、缩放与诊断

适用于 Fluent 压力基求解器。先从残差监控设置确认求解器类型、缩放选项、归一化及重启历史。

## 残差代表什么

设 $b_P$ 为单元 P 离散连续性方程的质量失衡率。未缩放残差对每个单元先取绝对值，再求和。只有在稳态、无质量源且网格固定时，单元失衡才可直接按各面向外为正的质量流率求和。

$$
R_c=\sum_P\lvert b_P\rvert,\qquad b_P=\sum_{f\in\partial P}\dot m_f
$$

有质量源、非稳态积累或移动网格时，按实际离散方程计入相应项。两个单元的失衡率分别为 +1 和 −1 kg/s 时，带符号和为零，但未缩放残差为 2 kg/s。

## 如何读曲线

- Fluent 2024 R2 的全局缩放用缩放基准建立时前五次迭代的连续性残差最大绝对值作分母。在分母非零且未另行归一化时，

$$
R_{c,\mathrm{global}}^{(k)}
=\frac{R_c^{(k)}}{\max_{1\le j\le5}\lvert R_c^{(j)}\rvert}
$$

- 接近收敛的初场可能使新建的分母很小。续算时先查基准是否沿用。不要假设每次重启都会重算，也不要跨方程直接比较残差大小。
- 局部缩放可启用增强连续性公式，涉及各单元面质量流率的绝对值。以当前版本和选项为准。残差监控中的额外归一化还会改变曲线数值。

## 残差长期偏高时

先按[残差判据](residual-convergence-criteria.md)确认阈值，再对照[停滞](../heuristics/residual-stagnation-diagnosis.md)和[振荡](../heuristics/residual-oscillation-diagnosis.md)的分窗证据。仅凭连续性曲线无法判定假收敛。

先核对监控设置和原始记录，再查看[全域守恒与工程监控量](convergence-and-conservation.md)。若可读取单元质量失衡场，定位高值区与差网格、回流边界或剪切层的关系。排查入口湍流、松弛、耦合和高阶离散振荡。持续周期性波动时评估稳态假设。调整前按[恢复规则](../heuristics/divergence-recovery-matrix.md)核对计划与授权。

依据 [Fluent 2024 R2 用户指南第 36.15 节，式 36–30 至 36–32](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_monitor.html)。

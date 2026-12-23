---
id: omp-public/concepts/residual-convergence-criteria
aliases: [残差标准, 残差阈值, 残差收敛标准, residual criteria, residual limits]
kind: concept
title: 按方程和缩放方式选择残差判据
stage: [L1, L3, L4]
tags: [residual-criteria, equation-limits]
summary: 先核对激活方程、全局或局部缩放、额外归一化和实际阈值，再联合检查守恒与工程量。
applies_to: [all]
---

# 按方程和缩放方式选择残差判据

当前稳态压力基流程按方程使用绝对判据。先读被冻结的 `residual_limits` 和 `residual_sources`，再核对求解器回读。全局缩放且未额外归一化时，连续性、速度、湍流及独立组分默认 $10^{-3}$，能量默认 $10^{-6}$。局部缩放稳态默认 $10^{-5}$。未缩放或另行归一化须逐项明确。

项目以 $q_i=R_i/T_i$ 比较残差 $R_i$ 和对应正阈值 $T_i$。所有 $q_i\leq 1$ 仅通过残差这一项。不要把不同缩放的原始值横向比较，也不要把流量的绝对容差当成残差。收紧前先给出敏感性证据和计算代价。

参见 [Fluent 2024 R2 残差监控](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_monitor.html)与[联合收敛判断](convergence-and-conservation.md)。

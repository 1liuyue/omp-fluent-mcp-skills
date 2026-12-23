---
id: omp-public/heuristics/discretization-warmup-and-stat-conventions
kind: heuristic
title: 初始化、离散格式与预热后的验收
stage: [L3, L4]
tags: [discretization, simple, warmup, hotr, initialization]
summary: 按冻结计划选择初始化和离散格式。一阶预热用于改善初场，切回目标格式后重新检查残差、守恒与目标量稳定性。截面统计口径需保持一致。
applies_to: [all]
---

# 初始化、离散格式与预热后的验收

1. 新算例按预览确认的初始化方法起算。已有匹配的 Case/Data 续算时不要重新初始化。核对每个启用方程支持的离散格式。
2. 一阶迎风的数值扩散会抹平速度或浓度梯度。若目标计划为二阶，优先检查网格、边界和初始场。只有已冻结且获授权的预热或恢复步骤才可临时降阶。
3. 回到目标格式后，重新积累足够的监控窗口。预热阶段的稳定不能代替[最终收敛与守恒](../concepts/convergence-and-conservation.md)检查。报告各阶段格式、步数和切换依据。

跨工况使用同一[截面平均定义](../concepts/postprocessing-averaging.md)和[标准差口径](../concepts/section-uniformity-rsd.md)。

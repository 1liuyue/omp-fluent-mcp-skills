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
2. 流动斜穿网格线时，一阶迎风的数值扩散会抹平速度或浓度梯度，可能高估混合效果。三角形或四面体网格通常优先评估二阶，流向与网格高度对齐的简单层流可另做误差对比。见 [Fluent 2024 R2 §36.2](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_choose_disc.html)。若目标计划为二阶，优先检查网格、边界和初始场。只按冻结计划中的预热阶段使用一阶格式，不能把降阶当作停滞时的自动恢复动作。
3. 回到目标格式后，重新积累足够的监控窗口。预热阶段的稳定不能代替[最终收敛与守恒](../concepts/convergence-and-conservation.md)检查。报告各阶段格式、步数和切换依据。

跨工况使用同一[截面平均定义](../concepts/postprocessing-averaging.md)和[标准差口径](../concepts/section-uniformity-rsd.md)。

---
id: omp-public/concepts/transient-convergence
aliases: [瞬态收敛, 时间步内迭代, 时间步敏感性, transient convergence]
kind: concept
title: 瞬态内迭代和时间统计如何分开判断
stage: [L1, L3, L4]
tags: [transient-criteria, time-step]
summary: 区分时间步内求解误差、时间离散误差和统计采样误差。稳态窗口不能跨时间步套用。
applies_to: [all]
---

# 瞬态内迭代和时间统计如何分开判断

1. 核实时间推进方法。在迭代式瞬态求解中按各时间步检查绝对、相对或二者择一的判据。相对判据参照该时间步起始残差，跨步回升本身不能证明振荡。非迭代式时间推进需另查相应算法。
2. 单步检查应计入储存项、源项与边界输运。保留每步内迭代次数、触顶比例和时间步长。按[时间步、CFL 与采样间隔](transient-time-step.md)减小时间步并比较同一物理时间的关键量，评估时间离散误差。
3. 排除初始过渡后比较多个完整周期或独立时间段的均值、幅值、相位与不确定度。记录观测时长与采样频率。单步残差达标无法证明统计收敛。

依据 [Fluent 2024 R2 用户手册 第 36.15.1.7](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_monitor.html)。本卡供方案与历史复核使用。当前自动稳态控制器不执行瞬态切换。

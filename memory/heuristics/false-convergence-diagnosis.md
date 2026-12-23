---
id: omp-public/heuristics/false-convergence-diagnosis
aliases: [假收敛, 残差达标但, 残差很小但, 流量不守恒, false convergence, false_convergence]
kind: heuristic
title: 残差达标后如何识别假收敛风险
stage: [L3, L4]
tags: [false-convergence, premature-stop]
summary: 所有残差已达标，但同一守恒项或已具备稳定窗口的监控量连续 3 批未通过，提示仅按残差停算会有风险。
applies_to: [all]
---

# 残差达标后如何识别假收敛风险

分别报告首次残差达标步、冲突指标、实测值和阈值。每项冲突单独计数，任何方程再超限或该项恢复即清零。守恒可从首批检查，漂移与极差需等完整窗口。证据缺失时报告未知，不能填零。

核实通量符号、分母、源项、单位和监控位置，比较后续同设置样本的变化。风险可随计算推进解除。单一时点不足以证明假收敛，联合通过也不能代替独立物理验证。只有残差记录时不做此诊断。

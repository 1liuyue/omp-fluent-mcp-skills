---
id: omp-public/pitfalls/PF-SP0-TIME-SWITCH-RESIDUALS
kind: pitfall
title: PF-SP0-TIME-SWITCH-RESIDUALS
stage: [L3, L4]
tags: [pitfall, transient, sp0, residual, convergence]
summary: SP0 切换时间模式时可能重置方程收敛阈值。仅在受控切换时重新应用冻结监控设置，推进前逐项回读。
applies_to: [all]
severity: blocker
symptom_patterns:
- energy.absolute_criteria
- settings_drift:stage_
code_patterns:
- absolute_criteria
- steady_to_transient
auto_action: inspect_transient_step_history
---

## 现象

Fluent 24.2 SP0 build 10192 密度基隐式求解器，稳态阶段结束时能量残差阈值为 `1e-6`。切换为一阶隐式瞬态后，首步前的回读值变成了 `1e-3`，触发事务回滚。

## 处理

稳态收敛且已保存交接文件后，在同一受控阶段内读回新的时间模式。若模式确实发生改变，按冻结规格逐项确认方程监控开关、收敛检查与绝对阈值，接着校验完整设置。后续阶段、步末和冷重载只读核验，发现漂移即停。不得通过放宽阈值、跳过校验或沿用回滚样本来恢复运行。

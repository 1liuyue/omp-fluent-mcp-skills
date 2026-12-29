---
id: omp-public/heuristics/divergence-recovery-matrix
aliases: [发散, 残差爆炸, 数值震荡, 不收敛]
kind: heuristic
title: 求解发散诊断与有界单变量恢复矩阵
stage: [L3]
tags: [recovery, divergence, urf, backflow, hard-boundary]
summary: 发散恢复严格遵循“每次只改一个主变量 + 检查点前置 + 硬边界立即停机 + 禁降验收标准”。
applies_to: [all]
---

# 发散诊断与单变量恢复矩阵

## 1. 硬边界（立即停机，禁止自动试错）

- `negative_cell_volume` / `mesh_topology_corrupt` → 定位网格与拓扑问题，保留原输入。修复另按任务范围执行。
- `nan_or_inf` / 负残差 → 记录方程、批次与原值，核对检查点和事务结果。停止不等于已回滚。
- `license_lost` → 记录许可丢失。许可就绪只认功能签出探针 `PROBE_PASS`，`HashMismatch` 不作许可门禁；运行时 Profile 漂移需另做 SP0 验证。
- `physics_assumption_change` → 报告物性或模型假设冲突，澄清影响结论的缺项后另拟冻结方案，不作为恢复参数。

## 2. 趋势与恢复边界

- [停滞](residual-stagnation-diagnosis.md)先查方程、缩放和守恒。只读复核止于诊断。实算时由 Python 核对冻结计划、求解与恢复权限、操作资格、有效检查点、尝试次数及预算。按序每次只调 `urf_pressure` 或 `urf_momentum` 之一；回读后检查完整试算窗，未改善则停并核查回滚结果。未证实回滚时按[中断对账](../contracts/verdict-and-grant-boundary.md)处理。
- [振荡](residual-oscillation-diagnosis.md)、[假收敛风险](false-convergence-diagnosis.md)和持续增长仅提示复核。例如 v3 中同一方程的正残差比在完整趋势窗内严格上升、末值至少为初值 10 倍且超限时提示增长风险；锯齿式增长也可能触发。以实际诊断证据为准，与求解器已报发散或非有限值分开处理。
- 回流持续时检查出口设置、截断位置和回流组分。网格、模型、耦合方式和离散方案变更须另拟方案。严禁自动放宽残差或守恒容差。

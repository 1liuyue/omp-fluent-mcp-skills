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

- `negative_cell_volume` / `mesh_topology_corrupt` → 回退网格阶段修复。
- `nan_or_inf` / 负残差 → 停止迭代并回滚至最近有效检查点。
- `license_lost` → 转入 `ansys-license-recovery` 诊断。
- `physics_assumption_change` → 涉及物性/模型假设变更，必须重新审批。

## 2. 趋势与恢复边界

- [停滞](residual-stagnation-diagnosis.md)先查方程、缩放和守恒。仅当冻结计划、授权、检查点、恢复次数与剩余步数允许时，才可按序单独调整 `urf_pressure` 或 `urf_momentum`。回读后比较试算窗，未改善按原流程停止、回滚并核验。
- [振荡](residual-oscillation-diagnosis.md)、[假收敛风险](false-convergence-diagnosis.md)和持续增长仅提示复核。v3 中同一方程在完整趋势窗内严格上升、末值至少为初值 10 倍且超限，提示增长风险。它与求解器已报发散、非有限值等硬错误分开处理。
- 回流持续时检查出口设置、截断位置和回流组分。网格、模型、耦合方式和离散方案变更须另拟方案。严禁自动放宽残差或守恒容差。

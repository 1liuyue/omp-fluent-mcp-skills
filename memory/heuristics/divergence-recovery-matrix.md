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

## 2. 常见软发散单变量调节顺序

| 现象 | 首要排查 | 单变量微调动作 |
| --- | --- | --- |
| Continuity 剧烈振荡 | 出入口边界、质量平衡、压力速度耦合 | 先切 Coupled 或仅降低压力松弛因子（如 `0.3 -> 0.2`） |
| 湍流残差发散 | 入口湍流参数、近壁网格 | 仅降低 `k`/`omega` 松弛因子或先用一阶迎风预热 100 步 |
| 压力出口持续回流 | 出口位置过近、涡脱落区截断 | 评估延长出口段，绝不静默忽略回流 |

严禁以“放宽残差或守恒容差”作为恢复手段。

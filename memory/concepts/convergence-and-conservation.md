---
id: omp-public/concepts/convergence-and-conservation
aliases: [收敛判据, 质量守恒, 热量守恒, 能量守恒, 通量平衡, 假收敛, mass balance]
kind: concept
title: 多证据收敛与守恒判据
stage: [L3, L4]
tags: [convergence, residuals, mass-balance, energy-balance, monitors]
summary: 严禁仅凭单个残差判断收敛；必须联合所有启用方程残差、质量/能量守恒、关键工程监控量平稳性与非有限数检查。
applies_to: [all]
---

# 多证据收敛判据

## 1. 必须联合检查的 5 项证据

1. **全方程残差**：核对物理模型实际启用的全部方程均存在且有限（缺失任意方程 → `UNKNOWN`，含 `NaN`/`Inf` → `FAIL`）。
2. **质量守恒**：$|\dot{m}_{\text{in}} + \dot{m}_{\text{out}}| / \dot{m}_{\text{in}} \le \text{tol}$（常规内部流动建议 $\le 0.1\%$）。
3. **能量守恒（开启能量方程时）**：净热流误差 $\le 1\%$；等温工况诚实标记 `N/A`。
4. **工程监控量平稳性**：如压降、出口均速、壁面传热系数在最近窗口（如 100 步）相对漂移小于容差且连续保持。
5. **物理合理性**：无非物理负绝对压力、无回流污染目标截面（若存在出口回流须评估计算域延长）。

## 2. 瞬态算例特别约束

- 不可直接套用稳态残差阈值；须额外核验时间步独立性、每时间步内迭代收敛与统计平均窗口充分性。

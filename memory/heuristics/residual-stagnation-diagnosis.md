---
id: omp-public/heuristics/residual-stagnation-diagnosis
aliases: [残差停滞, 残差不再下降, 残差不降, 残差平台, stagnation, residual plateau]
kind: heuristic
title: 残差停滞时核查哪些证据
stage: [L3, L4]
tags: [residual-stagnation, stagnation]
summary: 同一方程持续超限而变化很小才提示停滞。检查缩放、守恒、目标漂移和主导方程，再核对冻结恢复计划。
applies_to: [all]
---

# 残差停滞时核查哪些证据

稳态策略 v3 的趋势窗至少 6 个样本，且满足双窗样本数和实际跨度。逐方程检查残差与阈值之比。全窗均大于 1，极差不超过前窗均值的 10%，两窗均值相对变化绝对值不超过 `stagnation_drop`（默认 2%）才报平台。持续上升、明显衰减和换方程主导时分别核对原曲线。

先查[连续性缩放](../concepts/continuity-residual-scaling.md)、回流和网格薄弱位置。只有主导方程也停滞、未伴随其他信号且冻结的停滞门槛满足，才进入[单变量恢复检查](divergence-recovery-matrix.md)。卡片不给出调参值；无方案时报告证据，不放宽判据。

复核时将触发批、冻结计划中的变更、实际调整段的事务与检查点逐项对齐，再看后续完整试算窗。普通迭代段的检查点不能代替调整段。回读一致仅说明设置生效，试算窗改善也不能代替最终的残差、守恒和工程量联合验收。

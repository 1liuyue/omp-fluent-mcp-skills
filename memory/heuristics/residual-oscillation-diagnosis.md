---
id: omp-public/heuristics/residual-oscillation-diagnosis
aliases: [残差振荡, 残差震荡, 残差来回波动, 锯齿波动, oscillation, oscillating residuals]
kind: heuristic
title: 区分持续振荡、单次尖峰与衰减
stage: [L3, L4]
tags: [residual-oscillation, oscillation]
summary: 按方程或未稳定的工程量检查重复反向、幅度和衰减。排查采样与边界影响，保留原序列，不自动切换求解方法。
applies_to: [all]
---

# 区分持续振荡、单次尖峰与衰减

稳态策略 v3 在有效趋势窗内逐项追踪峰谷。残差比至少一次超 1，有效摆幅取全窗均值的 10%，后窗峰值须至少为前窗峰值的 70%。未稳定的工程量以自身稳定容差为有效摆幅。

累计至少 3 次有效反向，前后半窗各至少一次，全窗极差至少为有效摆幅的 2 倍，后半窗极差至少为前半窗的 60%。这是项目筛查规则。采样过稀会漏检，单次尖峰和明显衰减需另查。核对原始频率、网格、回流及压力速度耦合。未经独立时间序列验证不能宣称物理周期或自行切换瞬态。

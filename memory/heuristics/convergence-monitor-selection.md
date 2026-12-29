---
id: omp-public/heuristics/convergence-monitor-selection
aliases: [收敛监控量, 监控量怎么选, 监控哪些量, monitor selection]
kind: heuristic
title: 根据工程问题选择监控量
stage: [L1, L3, L4]
tags: [monitor-selection, objective-monitor]
summary: 先明确决策量、位置、单位与容差。端口流率之外，再按工况选择压差、温度或独立组分质量分数。
applies_to: [all]
flow_domain: internal
---

# 根据工程问题选择监控量

- 若内流监控量是质量加权静压差，按每对入口和出口统一取面与参考压力。截面变化时速度头也会变化，评估不可逆损失需另查总压、做功与高程，参见[压力边界](../concepts/pressure-boundaries.md)。热问题检查各出口温度和能量收支。混合问题跟踪各出口独立组分质量分数和所有组分收支。
- 说明关心的是净流量、单向流出还是面积平均。低浓度和近零量给有单位的绝对容差。显式监控清单会替换默认工程量，须列全。每个流动端口仍检查质量流率。
- 截面均匀性、最高壁温、局部峰值需要独立的场或报告证据。列明缺口并安排保存频率，不能拿出口均值替代。研究目标另查独立窗口。

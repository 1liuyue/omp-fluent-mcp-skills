---
id: omp-public/concepts/postprocessing-averaging
aliases: [截面平均, 面积平均, 流量加权, 浓度加权, 色块, 平滑, 色标, 颜色范围, 颜色刻度, colorbar, color scale, area average, mass flow weighted, smooth, smoothing]
kind: concept
title: 后处理截面平均方式与插值忠实性
stage: [L4, L5]
tags: [postprocessing, area-weighted, mass-weighted, interpolation, visualization]
summary: 定量计算优先采用面积加权或质量流量加权平均而非裸点算术平均；可视化平滑不得篡改原始数据极值。
applies_to: [all]
---

# 后处理平均与插值忠实性

## 1. 常用截面统计指标区分

- **面积加权平均（Area-Weighted Average）**：$\bar{\phi}_A = \frac{1}{A}\int \phi \, \mathrm{d}A$，适用于压力、截面法向速度、壁面热流。
- **质量流量加权平均（Mass-Weighted Average）**：$\bar{\phi}_m = \frac{\int \phi \rho |\mathbf{v}\cdot\mathbf{n}| \, \mathrm{d}A}{\int \rho |\mathbf{v}\cdot\mathbf{n}| \, \mathrm{d}A}$，适用于总压、总温、组分质量分数。
- **速度均匀性系数**：基于面积加权的速度偏差指标，比单纯采样点算术均值更能反映流场均匀性。

## 2. 可视化与数据忠实性

- 定量指标**始终**基于原始网格单元/面数据计算，绝不基于插值像素反算。
- 跨工况或跨截面对比云图必须统一色标范围（`shared_range=True`），并校验色标端点完整覆盖所有子图实际 `[min, max]`。
- 禁止为视觉美观掩盖局部极值或跨过空洞/障碍物强行三角剖分。

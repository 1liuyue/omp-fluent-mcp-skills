---
id: omp-public/concepts/postprocessing-averaging
aliases: [截面平均, 面积平均, 流量加权, 浓度加权, 色块, 平滑, 色标, 颜色范围, 颜色刻度, colorbar, color scale, area average, mass flow weighted, smooth, smoothing]
kind: concept
title: 截面平均、回流处理与原始数据保护
stage: [L4, L5]
tags: [postprocessing, area-weighted, mass-weighted, interpolation, visualization]
summary: 区分面积加权、绝对质量流量加权、单向流出平均与带符号净输运。质量分数与摩尔分数使用相应通量。可视化平滑不能改写原始极值和积分。
applies_to: [all]
---

# 截面平均、回流处理与原始数据保护

在固定截面上先选正法向 $\mathbf n$。令 $u_n=\mathbf u\cdot\mathbf n$，定义质量通量密度 $j=\rho u_n$。使用面元实际面积，避免加密区因采样点多而被重复加权。

## 先确定要回答的问题

$$
\langle\phi\rangle_w=\frac{\int_A w\phi\,\mathrm dA}{\int_A w\,\mathrm dA}
$$

| 问题 | 权重 w | 解释 |
| --- | --- | --- |
| 截面上平均多大 | 1 | 面积平均。法向速度的面积平均乘面积得到有符号体积流量 |
| Fluent 的质量加权平均是多少 | 质量通量的绝对值 | 正向流和反向流都贡献正权重 |
| 沿正向流出的介质组成如何 | max(j, 0) | 只计正向流动。另报反向流量 |
| 净输运对应的混合值是多少 | j | 仅在净流率明显非零时可用。带符号比值可能超出局部极值范围 |

例如正向流量为 2 kg/s、质量分数为 0.4，反向流量大小为 1 kg/s、质量分数为 0.1。绝对流量加权为 0.3，只算正向为 0.4，净输运比为 0.7。三者不能混用。

质量分数配质量通量，摩尔分数配摩尔通量。组分扩散显著时还需单列扩散通量。分母接近零时，报告各分量并停止求比。测点离散程度见[截面 RSD](section-uniformity-rsd.md)。

## 图件与数值分开验收

用原始单元或面数据算积分和极值，记录截面重构与插值方法。平滑只用于显示。保留壁面、空洞与不连通区的遮罩。多工况对比使用相同单位和色标范围，核对所有面板的原始极值，标出超出显示范围的数值。不得从云图像素反算统计量。

参考 [Fluent 表面积分及质量加权定义](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_compute_surfint.html)。

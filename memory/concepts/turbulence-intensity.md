---
id: omp-public/concepts/turbulence-intensity
kind: concept
title: 入口湍流强度估算与流场脉动统计
aliases: [湍流强度, 湍流度, 入口湍强, 湍动能, turbulence intensity]
stage: [L1, L3, L4]
tags: [turbulence-intensity, inlet-turbulence, turbulent-kinetic-energy]
summary: 区分充分发展管流的入口经验式、RANS 湍动能对应的速度脉动和单分量时间统计。声明强度按比例或百分数输入，以及参考速度的取法。
applies_to: [all]
---

# 入口湍流强度估算与流场脉动统计

有实测或可信上游剖面时优先使用。仅在缺少入口湍流数据、且接近充分发展的光滑管湍流时，用下式估算入口强度。

$$
I_{\mathrm{in}}\approx0.16\,\mathrm{Re}_{D_h}^{-1/8},
\qquad k_{\mathrm{in}}\approx\frac{3}{2}(U_{\mathrm{in}}I_{\mathrm{in}})^2
$$

这里用水力直径和截面平均速度定义雷诺数，第二式采用各向同性近似。`operating_scales` 的 `turbulence_intensity` 用比例，5% 写成 0.05。向标有百分号的界面输入时换成 5。负荷变化时按入口数据来源重评，不能把经验式直接套到弯头下游。

## 如何读流场结果

若 $k$ 是单位质量湍动能，三分量脉动方差的平均值为 $2k/3$。以给定正速度 $U_{\mathrm{ref}}$ 归一化，可定义

$$
I_k=\frac{\sqrt{2k/3}}{U_{\mathrm{ref}}},\qquad
I_a=\frac{\sqrt{\overline{(u_a-\overline{u_a})^2}}}{U_{\mathrm{ref}}}
$$

右式需要轴向速度的时间序列。各向异性流动中两式通常不同。稳态 RANS 迭代历史无法提供真实的时间脉动。比较局部速度、截面平均速度或入口速度作分母的结果前，先统一参考值。分母趋零时报告有量纲的脉动速度。

参考 [Fluent 入口湍流参数](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_bcs_sec_bound_cond.html)。测点间的空间离散程度见[截面 RSD](section-uniformity-rsd.md)。

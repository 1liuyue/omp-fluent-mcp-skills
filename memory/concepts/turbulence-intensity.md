---
id: omp-public/concepts/turbulence-intensity
kind: concept
title: 入口湍流强度估算与流场脉动统计
aliases: [湍流强度, 湍流度, 入口湍强, 湍动能, 湍流长度尺度, 湍流尺度, 湍流黏度比, 湍流粘度比, 水力直径, 湍流衰减, turbulence intensity, turbulence length scale, viscosity ratio, hydraulic diameter]
stage: [L1, L3, L4]
tags: [turbulence-intensity, inlet-turbulence, turbulent-kinetic-energy]
summary: 入口湍流强度需配合长度尺度或黏度比。区分充分发展管流、上游障碍物和转捩前缘的取值依据，核对比例和百分数、湍动能换算与时间统计。
applies_to: [all]
---

# 入口湍流强度估算与流场脉动统计

有实测或可信上游剖面时优先使用。仅在缺少入口湍流数据、且接近充分发展的光滑管湍流时，用下式估算入口强度。

$$
I_{\mathrm{in}}\approx0.16\,\mathrm{Re}_{D_h}^{-1/8},
\qquad k_{\mathrm{in}}\approx\frac{3}{2}(U_{\mathrm{in}}I_{\mathrm{in}})^2
$$

这里用水力直径和截面平均速度定义雷诺数，第二式采用各向同性近似。`operating_scales` 的 `turbulence_intensity` 用比例，5% 写成 0.05。向标有百分号的界面输入时换成 5。负荷变化时按入口数据来源重评，不能把经验式直接套到弯头下游。

## 入口还需要哪个尺度

| 已知条件 | 取值方法 | 复核 |
| --- | --- | --- |
| 充分发展内流 | 可选 `Intensity and Hydraulic Diameter`，$D_h=4A/P_w$，估算湍流长度尺度 $\ell\approx0.07D_h$ | 水力直径字段填 $D_h$，不能把已乘 0.07 的 $\ell$ 再填进去 |
| 格栅、孔板、喷口支配入口扰动 | 按产湍结构的特征尺度和上游发展距离选取，优先使用匹配剖面 | 不能照搬主管直径。已形成入口边界层时，按其实际厚度估算大涡尺度 |
| 已知湍流黏度比 | `Intensity and Viscosity Ratio` 用 $\mu_t/\mu$，无量纲 | 核对输入处与目标位置的衰减。自由来流和充分发展管流不能共用一个默认比值 |

项目 `operating_scales` 的初估取 $C_\mu=0.09$、$\ell=$ `length_scale_ratio` 乘 `length_m`，比值默认 0.07。核对该长度是否恰为所需尺度。用下式检查入口量级，$\epsilon$ 单位 m²/s³，$\omega$ 单位 s⁻¹。

$$
\epsilon=C_\mu^{3/4}k^{3/2}/\ell,\qquad
\omega=\frac{\sqrt{k}}{C_\mu^{1/4}\ell}
$$

例如 $U=10$ m/s、$I=0.05$、$D_h=1$ m，得 $\ell=0.07$ m、$k=0.375$ m²/s²、$\epsilon\approx0.5391$ m²/s³、$\omega\approx15.972$ s⁻¹。项目流动端口的 `turbulence_intensity` 按比例，常规双方程模型配 `hydraulic_diameter_m` 或 `viscosity_ratio`，两者互斥。SA 路线需 `viscosity_ratio`。计算出 ε、ω 不表示可以直接填入这些字段。

[Transition SST 入口建议 §4.7.4](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_turb_sst_inlet.html) 特别强调目标物体附近的实际强度。条件允许时从入口黏度比约 1–10 评估，核对衰减到前缘后是否符合实测。过高的比值（如 > 100）可能改变层流段摩阻，物体周围强度低于约 0.1% 还要检查转捩延迟。不要为满足建议改写实测来流。

## 如何读流场结果

若 $k$ 是单位质量湍动能，三分量脉动方差的平均值为 $2k/3$。以给定正速度 $U_{\mathrm{ref}}$ 归一化，可定义

$$
I_k=\frac{\sqrt{2k/3}}{U_{\mathrm{ref}}},\qquad
I_a=\frac{\sqrt{\overline{(u_a-\overline{u_a})^2}}}{U_{\mathrm{ref}}}
$$

右式需要轴向速度的时间序列。各向异性流动中两式通常不同。稳态 RANS 迭代历史无法提供真实的时间脉动。比较局部速度、截面平均速度或入口速度作分母的结果前，先统一参考值。分母趋零时报告有量纲的脉动速度。

参考 [Fluent 入口湍流参数](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_bcs_sec_bound_cond.html)。测点间的空间离散程度见[截面 RSD](section-uniformity-rsd.md)。

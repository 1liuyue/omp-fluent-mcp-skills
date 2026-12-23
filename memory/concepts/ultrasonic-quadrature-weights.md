---
id: omp-public/concepts/ultrasonic-quadrature-weights
aliases: [超声波权重, 多声道, 声道权重, 声道积分, 声道布置, ultrasonic quadrature]
flow_domain: internal
kind: concept
title: 圆管多声道积分的 Gauss-Jacobi 与 OWICS 权重
stage: [L4, L5]
tags: [ultrasonic, quadrature, gauss-jacobi, owics, jacobi-polynomial, flowmeter, weights, iec-60041]
summary: 区分 Jacobi 原始权重、弦长系数与速度权重。给出对称平行弦的节点、换算公式和四声道数值对照，核查均匀流响应与实际仪表修正。
applies_to: [all]
---

# 圆管多声道积分的 Gauss-Jacobi 与 OWICS 权重

适用于圆截面上的平行直弦。令 $R$ 为半径，$z=y/R$ 为有符号的无量纲偏心距，$v(z)$ 为该弦上轴向速度的线平均。投影弦长 $L(z)=2R\sqrt{1-z^2}$。先将实际声路的倾角与横向流动影响按[仪表模型](flowmeter-layout-error-evaluation.md)处理。

$$
Q=2R^2\int_{-1}^{1}\sqrt{1-z^2}\,v(z)\,\mathrm dz
$$

## 三种权重对应不同输入

取权函数 $(1-z^2)^\kappa$。节点为 $P_n^{(\kappa,\kappa)}$ 的零点。用 [SciPy 的 roots_jacobi](https://docs.scipy.org/doc/scipy/reference/generated/scipy.special.roots_jacobi.html) 传入 `n, kappa, kappa` 可得节点 $z_i$ 和原始权重 $a_i$。将几何因子中未包含在权函数内的部分乘回。

$$
w_i=\frac{a_i}{(1-z_i^2)^\kappa},\qquad
W_i=\frac{2}{\pi}\,w_i\sqrt{1-z_i^2}
$$

$$
Q\approx R\sum_i w_i L(z_i)v_i
=\pi R^2\sum_i W_i v_i
$$

左式传入投影弦长和线平均速度，右式仅传入线平均速度。用 $W_i$ 后不能再乘弦长。$L$ 也不能换成倾斜声路的三维长度。

如需独立复核原始权重，设 $P_n=P_n^{(\kappa,\kappa)}$ 采用标准 Jacobi 归一化。令 $P_n'$ 表示对 z 求导，则

$$
a_i=\frac{2^{2\kappa+1}\Gamma(n+\kappa+1)^2}
{n!\,\Gamma(n+2\kappa+1)(1-z_i^2)\,[P_n'(z_i)]^2}
$$

在 $\kappa=0.5$ 时，节点与第二类切比雪夫多项式的零点相同，可直接计算

$$
z_i=\cos\left(\frac{i\pi}{n+1}\right),\qquad
W_i=\frac{2(1-z_i^2)}{n+1}
$$

## 四声道复算

表中每行代表一对对称声道，权重均为单条声道值，保留六位小数。计算时保留完整精度。

| 方法及指数 | 位置 z | 弦长系数 w | 速度权重 W |
| --- | ---: | ---: | ---: |
| Gauss-Jacobi 0.5 | ±0.809017 | 0.369316 | 0.138197 |
| Gauss-Jacobi 0.5 | ±0.309017 | 0.597566 | 0.361803 |
| OWICS 0.6 | ±0.799639 | 0.371884 | 0.142163 |
| OWICS 0.6 | ±0.303783 | 0.588228 | 0.356780 |

均匀流输入时，前一组速度权重之和为 1，后一组约为 0.997886。后者引入额外的近壁速度衰减假设。若仪表使用归一化或校准修正，请明示算法并分别报告修正前后的偏差。不能将一个流型上的改进幅度推广到所有流型。

参考 [Tresch、Staubli 与 Gruber 的多声道积分方法比较](https://ighem.org/Paper2006/d6.pdf)。

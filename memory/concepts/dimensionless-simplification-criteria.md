---
id: omp-public/concepts/dimensionless-simplification-criteria
kind: concept
title: 无量纲数与物理模型简化条件
stage: [L1, L3]
tags: [dimensionless, reynolds, mach, grashof, richardson, prandtl, incompressible, buoyancy, physics-oracle]
summary: 根据特征长度、速度、密度和物性估计 Re、Ma、Ri、Gr、Pr 与 Ra。区分低马赫数与恒密度条件，说明项目采用的浮力筛查阈值。
applies_to: [all]
aliases: [雷诺数, 马赫数, 浮升力, 普朗特数, 理查森数, 自然对流, 可压缩性]
---

# 无量纲数与物理模型简化条件

先说明特征速度 $U$、长度 $L$、密度 $\rho$ 和物性评价温度。流速用 m/s，长度用 m，绝对温度用 K。动力黏度为 $\mu$，运动黏度为 $\nu=\mu/\rho$。不同工况沿用可比的尺度。

## 惯性、黏性和压缩性

$$
\mathrm{Re}=\frac{UL}{\nu},\qquad
D_h=\frac{4A}{P_w},\qquad
\mathrm{Ma}=\frac{U}{a}
$$

管流通常取体积流量除以流通面积 A 为特征速度，取水力直径为特征长度，$P_w$ 是湿周。约 2300 和 4000 只用于普通直圆管转捩的初筛。扰动、入口发展、曲率与其他几何需单独评估。

$a$ 是当地声速。量热完全理想气体可用 $a=\sqrt{\gamma R_s T}$，其中 $\gamma$ 为比热比，$R_s$ 为比气体常数。对低马赫数等熵减速到滞止状态，密度相对增量近似为

$$
\frac{\rho_0-\rho}{\rho}\approx\frac{\mathrm{Ma}^2}{2}
$$

`operating_scales` 在 Ma ≥ 0.3 提醒评估可压缩性。即使马赫数很低，温度、组分和静压变化也可能改变密度。不要将上式当作全域密度变化上界。参考 [NASA 等熵关系](https://www.grc.nasa.gov/WWW/k-12/VirtualAero/BottleRocket/airplane/ieisen.html)。

## 浮力与热扩散

令 $g$ 为重力加速度大小，$\beta$ 为体膨胀系数，$\alpha$ 为热扩散率，$c_p$ 为定压比热容，$\lambda$ 为导热系数。

$$
\mathrm{Pr}=\frac{\mu c_p}{\lambda}=\frac{\nu}{\alpha},
\qquad \mathrm{Gr}=\frac{g\beta\lvert\Delta T\rvert L^3}{\nu^2},
\qquad \mathrm{Ra}=\mathrm{Gr}\,\mathrm{Pr}
$$

$$
\mathrm{Ri}_\rho=\frac{gL\lvert\Delta\rho\rvert}{\rho U^2},
\qquad \mathrm{Ri}_T=\frac{\mathrm{Gr}}{\mathrm{Re}^2}
$$

这里比较量级。小密度差且主要由温差引起时，$\lvert\Delta\rho\rvert/\rho\approx\beta\lvert\Delta T\rvert$，两种 Ri 才近似相等。实际方向需另查重力与密度梯度。无强制流动时不要除以零，用 Gr、Ra 和边界条件分析自然对流。

项目按密度差估算的 Ri 小于 0.05 时标记强制对流，0.05 至 10（含端点）标记混合对流，大于 10 标记浮力主导。未提供密度差时没有该判定。小 Ri 仍可能需要求解传热。高 Pr 流体还需核查热边界层分辨率，参见[近壁网格](yplus-wall-treatment.md)。

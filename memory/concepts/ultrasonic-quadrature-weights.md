---
id: omp-public/concepts/ultrasonic-quadrature-weights
aliases: [超声波权重, 多声道, 声道权重, 声道积分, 声道布置, ultrasonic quadrature]
flow_domain: internal
kind: concept
title: 多声道超声波流量计积分权重系数推导（Gauss-Jacobi 与 OWICS）
stage: [L4, L5]
tags: [ultrasonic, quadrature, gauss-jacobi, owics, jacobi-polynomial, flowmeter, weights, iec-60041]
summary: 给出圆形截面多声道超声波流量计流量积分中 Gauss-Jacobi（kappa=0.5）与 OWICS（Voser/Tresch，kappa=0.6）两种数值求积权重系数与声道位置的数学推导及典型参数表。
applies_to: [all]
---

# 多声道超声波流量计积分权重系数推导（Gauss-Jacobi 与 OWICS）

> 依据：IEC 60041、ASME PTC 18、Voser (1999, ETH Zurich)、Tresch, Staubli & Gruber (2006)。

## 1. 圆形截面流量积分的统一数学形式

设圆形管道半径为 $R$，第 $i$ 条平行声道到管心的无量纲偏心距为 $z_i = d_i / R \in (-1, 1)$，对应弦长 $L(z_i) = 2R\sqrt{1 - z_i^2}$，该声道测得的线平均轴向流速为 $v_i = \bar{v}_a(z_i)$。圆形截面总体积流量为：

$$Q = \int_{-R}^{R} L(y)\,\bar{v}_a(y)\,dy = R \int_{-1}^{1} L(z)\,\bar{v}_a(z)\,dz = 2R^2 \int_{-1}^{1} \sqrt{1 - z^2}\,\bar{v}_a(z)\,dz$$

为了用 $n$ 条声道进行高阶数值求积，将待积函数分解为**权函数** $(1 - z^2)^\kappa$ 与光滑剩余函数 $g(z)$ 的乘积：

$$Q = R \int_{-1}^{1} (1 - z^2)^{\kappa} \underbrace{\frac{L(z)\,\bar{v}_a(z)}{(1 - z^2)^{\kappa}}}_{g(z)} dz \approx R \sum_{i=1}^{n} w_i^{\text{GJ}}(\kappa)\,g(z_i) = R \sum_{i=1}^{n} w_i \, L(z_i) \, v_i$$

## 2. 声道位置 $z_i$ 与权重系数 $w_i$ 的通用计算公式

给定权函数指数 $\kappa$（对称 Jacobi 多项式参数 $\alpha = \beta = \kappa$）：

1. **声道位置 $z_i = d_i / R$**：取 $n$ 阶对称 Jacobi 多项式 $P_n^{(\kappa, \kappa)}(z) = 0$ 的 $n$ 个实根（数值上可直接通过 Golub-Welsch 三对角矩阵特征值求解，如 `scipy.special.roots_jacobi(n, kappa, kappa)`）。
2. **标准 Gauss-Jacobi 求积节点权重 $w_i^{\text{GJ}}(\kappa)$**：
   $$w_i^{\text{GJ}}(\kappa) = \frac{2^{2\kappa+1}\,\big[\Gamma(n + \kappa + 1)\big]^2}{n!\,\Gamma(n + 2\kappa + 1)\,(1 - z_i^2)\,\big[P_n^{(\kappa,\kappa)\prime}(z_i)\big]^2}$$
3. **弦长型流量积分权重 $w_i$**（对应 $Q = R \sum_{i=1}^{n} w_i L_i v_i$）：
   $$w_i = \frac{w_i^{\text{GJ}}(\kappa)}{(1 - z_i^2)^{\kappa}}$$
4. **面积平均速度权重 $W_i$**（对应 $\bar{V} = Q / (\pi R^2) = \sum_{i=1}^{n} W_i v_i$）：
   $$W_i = \frac{2}{\pi}\,w_i \sqrt{1 - z_i^2} = \frac{2}{\pi}\,w_i^{\text{GJ}}(\kappa)\,(1 - z_i^2)^{0.5 - \kappa}$$

## 3. Gauss-Jacobi 与 OWICS 的本质区别

| 对比维度 | Gauss-Jacobi（经典 IEC 60041） | OWICS（Voser 1999 / Tresch 2006） |
| --- | --- | --- |
| **权函数指数 $\kappa$** | **$\kappa = 0.5$**（仅包含圆形弦长几何因子 $\sqrt{1-z^2}$） | **$\kappa = 0.6$**（在几何因子 $\sqrt{1-z^2}$ 基础上叠加湍流边界层因子 $(1-z^2)^{0.1}$） |
| **正交多项式** | $P_n^{(0.5, 0.5)}(z)$，即第二类 Chebyshev 多项式 $U_n(z)$ | 广义 Jacobi 多项式 $P_n^{(0.6, 0.6)}(z)$ |
| **解析闭式解** | 有解析式：$z_k = \cos\!\left(\frac{k\pi}{n+1}\right)$，$w_k = \frac{\pi}{n+1}\sqrt{1-z_k^2}$，$W_k = \frac{2}{n+1}(1-z_k^2)$ | 无初等闭式解，需数值求根与计算 $w_i^{\text{GJ}}(0.6)$ |
| **物理假设** | 隐含假设 $\bar{v}_a(z)$ 本身可用多项式逼近（对均匀流 $\sum W_i = 1$ 精确） | 显式计入圆管充分发展湍流在壁面处的速度陡降（$v(\pm 1)=0$） |
| **典型精度表现** | 充分发展湍流管流中存在微小系统偏高（约 $+0.1\% \sim +0.2\%$） | 充分发展湍流管流固有积分误差比 Gauss-Jacobi 降低约 $0.1\% \sim 0.2\%$ |

## 4. 典型 4 声道（$n = 4$）位置与权重对照表

| 方法 | 外侧声道位置 $z_{1,4} = d/R$ | 内侧声道位置 $z_{2,3} = d/R$ | 弦长权重 $w_{1,4}$ / $w_{2,3}$ | 速度权重 $W_{1,4}$ / $W_{2,3}$ |
| --- | --- | --- | --- | --- |
| **Gauss-Jacobi**（$\kappa = 0.5$） | $\pm 0.809017$ | $\pm 0.309017$ | $0.369316$ / $0.597566$ | $0.138197$ / $0.361803$ |
| **OWICS**（$\kappa = 0.6$） | $\pm 0.799639$ | $\pm 0.303783$ | $0.371884$ / $0.588228$ | $0.142163$ / $0.356780$ |

> 工程应用提示：
> 1. 若现场已按标准 IEC Gauss-Jacobi 位置（$\pm 0.8090, \pm 0.3090$）开孔，也可采用 Tresch 提出的固定位置修正权重（Modified OWICS）。
> 2. **强畸变/弯头下游流场不保证 OWICS 必然优于 Gauss-Jacobi**：当上游存在强烈偏流或旋流时，流场不再满足对称湍流边界层假设，必须结合 CFD 流场实算两种权重在全负荷与多方位角下的误差 $E_d$ 再作选型。

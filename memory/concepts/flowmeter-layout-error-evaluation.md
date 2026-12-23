---
id: omp-public/concepts/flowmeter-layout-error-evaluation
aliases: [皮托管, 流量计, 声路布置, 虚拟测量]
flow_domain: internal
kind: concept
title: 皮托管与超声波流量计的布置偏差
stage: [L4, L5]
tags: [pitot, ultrasonic, flowmeter, measurement-error, layout, line-integral, sampling]
summary: 同截面 CFD 积分作为数值参考。按点位、声路投影和仪表权重计算模拟流量，区分采样偏差、探头响应、时间差算法与现场测量误差。
applies_to: [all]
---

# 皮托管与超声波流量计的布置偏差

## 先统一参考量

选定下游方向和同一状态基准。固定截面 A 上的法向速度为 $u_a=\mathbf u\cdot\mathbf n$。对收敛结果积分得到工况体积流量 $Q_A$，与模拟仪表读数 $Q_M$ 比较。

$$
Q_A=\int_A u_a\,\mathrm dA,\qquad
E_d=\frac{Q_M-Q_A}{Q_A}\times100\%
$$

CFD 积分是数值参考，不能替代现场真值。正参考流量下，正偏差表示高估。净流量接近零时只报绝对差。变密度流动中质量守恒不保证体积流量沿程恒定，不能随意用质量流量除以一个平均密度。

## 点阵与声路

**理想点采样。** 测点代表面积 $A_i$ 时，按下式估算。等面积、每区一点时权重才相等。[布点半径](equal-area-traverse-method.md)与探头实际位置都要记录。

$$
Q_{M,P}=A\sum_i\frac{A_i}{A}u_{a,i}
$$

模拟真实皮托管还需差压、密度、方向响应、校准系数及仪表的平均顺序。速度平均与先平均差压再开方一般不同。

**斜声路。** 对低马赫数、近似恒声速的直线路径，单位方向为 $\mathbf e_j$，长度为 $\ell_j$。与轴线的夹角 $\varphi_j$ 满足 $\cos\varphi_j\ne0$。将声路投影换算为等效轴向读数的近似为

$$
v_j\approx\frac{\int_0^{\ell_j}\mathbf u(s)\cdot\mathbf e_j\,\mathrm ds}
{\ell_j\cos\varphi_j},\qquad
Q_{M,U}=A\sum_j W_jv_j
$$

若只评估截面布置，直接在投影弦上求轴向线平均并注明简化。交叉声路仅在对称性和权重满足条件时抵消横向分量。声速变化明显时需按实际传播时间和仪表算法模拟。

沿路径在近壁和高梯度处加密，逐次减小步长直到读数变化满足预定容差。只有静止无滑移壁面才可给壁面交点赋零速度。非均匀采样应按距离积分。按[多声道权重](ultrasonic-quadrature-weights.md)核准权重定义，再对比方位、负荷和最坏偏差。

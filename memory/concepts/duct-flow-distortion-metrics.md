---
id: omp-public/concepts/duct-flow-distortion-metrics
aliases: [烟囱, 烟道, 烟气管道, 烟气通道, 偏流角, 旋流角, 相对标准差, chimney, flue, stack flow]
flow_domain: internal
kind: concept
title: 烟道截面的偏流角、回流和旋流检查
stage: [L1, L4, L5]
tags: [duct-flow, yaw-angle, swirl, rsd, epa-method-1, distortion]
summary: 区分三维流向角与皮托管零位旋转角。保留轴向速度符号，单列回流和停滞点。按适用测量方法核验截面，速度和浓度 RSD 另查截面均匀性。
applies_to: [all]
---

# 烟道截面的偏流角、回流和旋流检查

先指定截面朝下游的单位法向量 $\mathbf n$。若截面倾斜，另记录管轴方向，明确角度以哪个方向为基准。

## 用有符号的轴向分量识别回流

$$
u_a=\mathbf u\cdot\mathbf n,\qquad
u_\perp=\lVert\mathbf u-u_a\mathbf n\rVert
$$

$$
\theta=\operatorname{atan2}(u_\perp,u_a)\,\frac{180^\circ}{\pi}
$$

θ 是速度与正向轴线的三维夹角。纯正向为 0°，横向为 90°，纯反向为 180°。速度为零时方向未定义，单列停滞点。接近零时报告判定阈值和受影响面积。用轴向速度的绝对值作分母会掩盖回流。

同时报告负轴向速度区域的面积占比、位置和反向流量。三维夹角没有旋向信息，判断旋流还要检查有符号的切向速度或说明所用旋流数的定义。

## 按测量方法判断

- [EPA Method 1 第 11.4 节](https://www.epa.gov/sites/production/files/2017-08/documents/method_1_3.pdf)用 S 型皮托管逐点找零。计算各点旋转角绝对值的算术平均，包含无需旋转的零值。超过 20° 时，该法判定流动条件不可接受。第 11.5 节的备选方法有独立的判据。
- [英国环境署测量截面指南](https://www.gov.uk/government/publications/monitoring-stack-emissions-measurement-locations/monitoring-stack-emissions-measurement-locations)对相应流速测量平面要求气流与管轴夹角小于 15°，并检查局部负流速、最低可测流速和最高与最低流速之比。逐点检查，不能用全截面平均角代替。
- CFD 可以筛查安装位置。要模拟皮托管转角，需定义探头坐标、转轴和响应模型。仅凭速度夹角不能签发现场合规结论。

截面布点见[等面积布点](equal-area-traverse-method.md)。评估空间均匀性见[速度与浓度 RSD](section-uniformity-rsd.md)。评估脉动强度见[湍流强度](turbulence-intensity.md)。

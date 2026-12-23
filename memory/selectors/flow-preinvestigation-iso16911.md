---
id: omp-public/selectors/flow-preinvestigation-iso16911
aliases: [预调查, 测流方案, iso 16911, 测点选型]
flow_domain: internal
kind: selector
title: 管道流场预调查与测流布置筛选
stage: [L4, L5]
tags: [iso-16911, pre-investigation, reproducibility, skewness, crest-factor, flowmeter, selector]
summary: 按匹配测点比较不同负荷的归一化速度剖面、半径两侧均值比和波峰因数。说明双侧 t 分位数及百分数换算，区分项目预筛与 ISO 16911-2 正式判定。
applies_to: [all]
---

# 管道流场预调查与测流布置筛选

[ISO 16911-2:2013](https://www.iso.org/standard/57948.html)涉及固定源排放流速与体积流量的自动测量系统。以下是 CFD 预筛方法。正式选型需按采用版本核对路径、归一化、测点数、阈值及选型表。不得把项目分级当成标准条文。

## 如何比较不同负荷

使用相同截面、方向和[测点布置](../concepts/equal-area-traverse-method.md)，保留每条直径的结果。先按[流向检查](../concepts/duct-flow-distortion-metrics.md)标注回流与停滞。以每个工况的正截面平均轴向速度为基准，将第 i 点的轴向速度归一化为 $x_{ji}$，j 为工况编号。

对两工况的 n 个有效配对点，项目可用下式描述归一化剖面差异。这里的 t 取累计概率分位数，两侧合计尾概率 0.05。

$$
R_f=t_{0.975,\,n-1}\sqrt{\frac{\sum_{i=1}^{n}(x_{1i}-x_{2i})^2}{2n}}
$$

n 至少为 2。例如 n 为 12 时，自由度为 11，系数约为 2.201。$R_f=0.05$ 对应 5%。确定性的两次 CFD 计算本身不能给出现场重复试验的 95% 置信区间。

## 检查偏心与尖峰

令 $a,b$ 是同一直径两侧等权测点的平均轴向速度，中心点不计入任一侧。对正向有效流速，计算

$$
S=\frac{\max(a,b)}{\min(a,b)},\qquad
\mathrm{CF}=\frac{u_{\max}}{\bar u}
$$

CF 的峰值与均值来自同一测点集合。S 等于 1 仅说明两侧均值一致，局部形状仍可能不对称。分母非正或接近零时暂停比值判断。S 与旋流数、统计三阶偏度和网格偏斜度均不同。

- 剖面平缓且跨负荷变化小时，用[虚拟测量](../concepts/flowmeter-layout-error-evaluation.md)验证单点或单声路的代表性。
- 存在偏心、尖峰或负荷敏感性时，对比正交多点、多声道和不同方位角的最坏偏差。
- 若测量截面不满足适用方法的要求，优先评估更换位置或整流。布点加密不能自动恢复合规性。

---
id: omp-public/concepts/section-uniformity-rsd
kind: concept
title: 截面均匀性与相对标准偏差 RSD
aliases: [相对标准差, 相对标准偏差, 浓度离散度, 均匀性系数, 变异系数, RSD, coefficient of variation]
stage: [L4, L5]
tags: [rsd, cov, ddof, uniformity, statistics]
summary: 测点样本、离散总体与面积加权截面使用不同分母。声明采样方式、权重、速度分量和浓度基准。均值接近零时停用 RSD。
applies_to: [all]
---

# 截面均匀性与相对标准偏差 RSD

空间离散程度、时间脉动和流量测量偏差回答不同的问题。比较截面前，先统一取样位置、时间窗口、轴向速度或速度模、质量分数或摩尔分数。一次计算只用一种口径。

## 等权点与加权截面

等权数据有 $N$ 个，均值为 $\bar x$。若报告标准差时扣除的自由度为 $d$，则

$$
s_d=\sqrt{\frac{\sum_{i=1}^{N}(x_i-\bar x)^2}{N-d}},
\qquad \mathrm{RSD}=\frac{s_d}{\lvert\bar x\rvert}\times100\%
$$

把指定点集视作完整离散总体时取 `ddof=0`。以独立样本估计总体方差时取 `ddof=1`，至少要有两个点。等面积设计不自动意味着样本独立。按[测点方案](equal-area-traverse-method.md)或试验约定选取分母并记录。

对覆盖整截面的面元，采用非负归一化面积权重 $w_i=A_i/\sum_j A_j$。面积加权总体的均值和标准差为

$$
\mu_A=\sum_i w_i x_i,\qquad
\sigma_A=\sqrt{\sum_i w_i(x_i-\mu_A)^2}
$$

以 $\sigma_A$ 和 $\mu_A$ 代入上面的百分比公式。不能直接对大小不等的面元等权计算，也不能把带符号的回流通量当作方差权重。

## 检查结果

- 两个等权点为 1 和 3 时，均值为 2。总体 RSD 为 50%，样本 RSD 约为 70.71%。若代表面积之比为 3∶1，面积均值为 1.5，面积 RSD 约为 57.74%。
- 只对有物理零点且均值明显远离零的量解释 RSD。均值接近检出限或正负速度抵消时，给出绝对标准差、回流范围与缺测比例。缺失值不可填零。
- 将混合限值按测量目标预先约定。低 RSD 仍需配合[通量加权浓度](postprocessing-averaging.md)和实际采样方案检查偏差。

参考 [NIST 变异系数与相对标准偏差](https://www.itl.nist.gov/div898/software/dataplot/refman2/auxillar/coefvari.htm)。

---
id: omp-public/concepts/velocity-profile-validation-metrics
kind: concept
title: 速度剖面的误差、相关性与确认不确定度
stage: [L4, L5]
tags: [validation, vv20, rmse, nrmse, mae, ccc, pearson, velocity-profile, uncertainty]
summary: 用同位置的模拟值与实测值求 RMSE、MAE、偏差和最大绝对误差。明确 NRMSE 分母，区分 Pearson 相关系数的平方与预测 R²，传播不确定度时考虑相关性。
applies_to: [all]
aliases: [速度剖面, 均方根误差, 决定系数, 剖面验证, 模拟与实测]
---

# 速度剖面的误差、相关性与确认不确定度

对齐坐标、速度分量、正方向、单位和平均窗口。记录插值、仪器空间分辨率、缺测和近壁点处理。设配对数为 N，模拟值为 $S_i$，实测值为 $D_i$，误差为 $e_i=S_i-D_i$。以下各点等权。若需表示面积或长度，另报权重。

$$
\mathrm{RMSE}=\sqrt{\frac{\sum_i e_i^2}{N}},\qquad
\mathrm{NRMSE}=\frac{\mathrm{RMSE}}{U_{\mathrm{ref}}}
$$

$$
\mathrm{MAE}=\frac{\sum_i\lvert e_i\rvert}{N},\qquad
\mathrm{Bias}=\frac{\sum_i e_i}{N},\qquad
E_{\max}=\max_i\lvert e_i\rvert
$$

报告各有量纲误差的单位、最大误差坐标和正参考速度的定义。NRMSE 写成百分数时乘 100。过零或近零剖面不用逐点百分比误差。归一化剖面只能说明形状相似程度。

## 为什么相关性高仍可能偏差大

当 $S=2D+5$ 且 D 有变化时，Pearson 相关系数为 1，但绝对值存在偏差。直接使用模拟值预测实测值时，决定系数为

$$
R^2_{\mathrm{pred}}=1-\frac{\sum_i e_i^2}{\sum_i(D_i-\bar D)^2}
$$

它可以为负，实测值恒定时分母为零。不要用 Pearson 相关系数的平方替代它。Lin 一致性相关系数也需与有单位的误差和数据范围一起解释。

## 分开报告比较误差与不确定度

对单个确认量，若数值、输入和实验三项误差贡献已折算成相同单位的标准不确定度且互不相关，可用

$$
u_{\mathrm{val}}^2=u_{\mathrm{num}}^2+u_{\mathrm{input}}^2+u_D^2
$$

若共享输入或测量来源，传播时要考虑协方差。扩展不确定度另报覆盖因子和依据。缺乏误差预算时仅说明已完成的比较，不默认某个 NRMSE 限值或 95% 覆盖率。

参见 [ASME V&V 20 的范围](https://www.asme.org/codes-standards/find-codes-standards/standard-for-verification-and-validation-in-computational-fluid-dynamics-and-heat-transfer)和 [NIST TN 1297](https://emtoolbox.nist.gov/publications/nisttechnicalnote1297s.pdf)。

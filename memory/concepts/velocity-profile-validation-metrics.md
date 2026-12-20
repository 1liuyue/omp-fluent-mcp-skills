---
id: omp-public/concepts/velocity-profile-validation-metrics
kind: concept
title: CFD 速度剖面验证与对比指标规范（ASME V&V 20 / AIAA G-077）
stage: [L4, L5]
tags: [validation, vv20, rmse, nrmse, mae, ccc, pearson, velocity-profile, uncertainty]
summary: 速度剖面定量验证以 RMSE、MAE、最大误差及显式声明分母的 NRMSE 为主指标，配合偏差与不确定度区间；Pearson r、R^2 与 Lin's CCC 不得作为主验收判据，过零剖面禁用 MAPE。
applies_to: [all]
---

# CFD 速度剖面验证与对比指标规范

> 依据：ASME V&V 20-2009 (R2021)、AIAA G-077-1998、Oberkampf & Trucano (2002, *Prog. Aerosp. Sci.* 38:209–272)。

## 1. 主指标体系（推荐报告模板）

对每条对比剖面与每个速度分量分别报告以下组合（避免单一标量掩盖误差结构）：

1. **均方根误差（RMSE）**（物理单位，如 $\mathrm{m/s}$，作为首选主指标）：
   $$\mathrm{RMSE} = \sqrt{\frac{1}{N}\sum_{i=1}^{N}(S_i - D_i)^2}$$
   平方项可防止正负误差相互抵消，并突出局部形状偏差。
2. **归一化均方根误差（NRMSE）**（**必须显式声明分母 $U_{\text{ref}}$**）：
   $$\mathrm{NRMSE} = \frac{\mathrm{RMSE}}{U_{\text{ref}}}$$
   $U_{\text{ref}}$ 应为全局固定的非零参考速度（如入口平均速度或截面主流平均速度），严禁省略分母定义（不同文献分别用均值、极差或入口速度，未声明则不可跨算例比较）。
3. **平均绝对误差（MAE）、平均带符号偏差（Bias）与最大绝对误差（Max Error）**：
   $$\mathrm{MAE} = \frac{1}{N}\sum_{i=1}^{N}|S_i - D_i|, \qquad \mathrm{Bias} = \frac{1}{N}\sum_{i=1}^{N}(S_i - D_i), \qquad E_{\max} = \max_i |S_i - D_i|$$
   其中 Bias 暴露系统性偏高/偏低，$E_{\max}$ 及其空间坐标暴露最差测点。
4. **无量纲归一化趋势对比（辅助核验）**：
   当数值与实验存在量级缩放（如缩尺模型或入口流量存在系统标定偏移）时，可补充归一化剖面 $u/u_{\max}$ 或 $u/U_{\text{bulk}}$ 的 RMSE，检验空间分布形态一致性，但不得替代物理量级误差。

## 2. 不确定度语境（ASME V&V 20 核心要求）

- **对比误差与验证不确定度**：
  $$E = S - D, \qquad u_{\text{val}}^2 = u_{\text{num}}^2 + u_{\text{input}}^2 + u_D^2$$
  模型误差估计区间为 $E - U_{\text{val},95} < \delta_{\text{model}} < E + U_{\text{val},95}$。
- **关键警示**：
  - 不存在放之四海而皆准的阈值（如“NRMSE < 5% 即验证通过”）；验收限必须与实验重复性/测量不确定度及工程用途绑定。
  - 若仅有单次实测剖面（$N_{\text{rep}} = 1$）且缺少重复性误差与网格收敛不确定度，该对比仅可称为**筛选/排序（screening/ranking）**，不得宣称完成 V&V 20 正式验证。
  - 测点与计算节点不重合时，必须如实记录插值方法（线性/样条）及是否剔除近壁点。

## 3. 常见统计指标误用禁区

| 指标 | 工程结论 | 禁用/慎用原因 |
| --- | --- | --- |
| **Pearson $r$ / 决定系数 $R^2$** | **仅作描述性参考，禁作验收判据** | 对平移偏差与比例缩放不敏感（$S = 2D + 5$ 仍可得 $r = 1$），极易对存在显著系统偏差的模型给出高分。 |
| **Lin's CCC（$\rho_c$）** | **仅作可选次级形态指标，禁作主判据** | 高度依赖样本跨度（少数点跨度大时，单点误差近 9% 仍可得 $\rho_c > 0.99$），无物理量纲且不包含测量/数值不确定度，不被 ASME V&V 20 或 AIAA G-077 列为标准验证指标。 |
| **MAPE / 逐点局部相对误差** | **过零或近零剖面严禁使用** | 在回流区、剪切层或近壁处 $D_i \to 0$ 时分母趋零导致发散或极端偏态，且对正负误差施加不对称惩罚。 |

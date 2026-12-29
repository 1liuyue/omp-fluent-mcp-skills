---
id: omp-public/concepts/wall-roughness
kind: concept
title: 粗糙壁的等效砂粒高度、粗糙度常数与首层约束
aliases: [壁面粗糙度, 粗糙度, 粗糙壁, 粗糙高度, 粗糙度常数, 等效砂粒, 等效砂粒粗糙度, 砂粒高度, roughness height, roughness constant, sand-grain, rough wall, Ks+, Ks, Cs]
stage: [L1, L2, L3, L4]
tags: [roughness, sand-grain, rough-wall, ks+, wall-roughness]
summary: Fluent 2024 R2 粗糙壁先查模型兼容性，区分等效砂粒高度 Ks、常数 Cs 和无量纲 Ks⁺。虚拟移壁与限制粗糙高度两种处理对首层加密有不同响应。
applies_to: [v242-sp0]
---

# 粗糙高度能否大于首层中心距

先核实**粗糙度模型和壁面处理**。Fluent 2024 R2 的标准粗糙壁有两种处理。只有先分清使用哪一种，才能决定首层加密会不会削弱粗糙度效应。

## 输入的物理意义

- `Roughness Height` 为等效砂粒高度 $K_s$，按长度输入，0 对应光滑壁。记录表面状态、单位、等效方法和数据来源。轮廓算术平均偏差 $R_a$、几何峰高、相对粗糙度和 $K_s$ 含义不同，不能无依据地等值替换。
- `Roughness Constant` 为无量纲 $C_s$。默认 0.5 来自均匀密排砂粒的管阻标定。任意涂层或肋条没有通用换算常数。缺少依据时列出候选范围并评估压降、摩阻和传热的敏感性。
- 按 [Theory Guide §4.18.5](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/x1-5720008.164.html) 的砂粒粗糙壁律，$K_s^+=\rho K_s u^\ast/\mu$，其中 $u^\ast=C_\mu^{1/4}\sqrt{k_P}$。水力光滑为 $K_s^+\le2.25$，过渡粗糙为 $2.25<K_s^+\le90$，完全粗糙为 $K_s^+>90$。这些数值只描述粗糙效应。[首层 y⁺](yplus-wall-treatment.md) 及层流转捩须分别判断。

## 先排除不支持的组合

按 [User's Guide §7.4.15.3](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_bcs_sec_bound_cond.html)，ε 方程模型配 EWT 或 Menter–Lechner 时不能直接叠加粗糙壁。另有限制涉及 Stress-Omega / Stress-BSL RSM、转捩 k–kl–ω 和特定 LES 壁面处理。以具体组合和版本核对。不得为凑齐选项擅自关闭粗糙度或更换模型。

| 标准粗糙壁处理 | 典型适用组合 | 网格含义 |
| --- | --- | --- |
| 虚拟移壁，式 4–419 | ω 型双方程模型，及配标准或可扩展壁函数的 k–ε 系列和适用的 ε 型 RSM | 按约半个粗糙高度修正壁距。原始首层中心距小于 $K_s$ 不自动构成违规，仍须检查所选近壁处理和层内分辨率 |
| 限制粗糙高度，式 4–418 | 其他兼容组合，例如 SA 的标准粗糙壁、配 r⁺ 谐和混合壁函数的 LES | 有效值受 $\min(K_s^+,y^+)$ 限制。为保留完整效应，手册要求 $y^+>K_s^+$。过度加密可能改变有效粗糙度 |

`High Roughness (Icing)` 是另一种模型，面向 SA 或 SST，需精细解析边界层。SST 对应 y⁺ 约 1，见[近壁模型限制 §4.18.3.4](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/section_kbf_dl4_vvb.html)。

对照不同网格时，逐壁保留 $K_s$、$C_s$、近壁选项、受限制区域及压降或热流变化。若加密改变了有效粗糙度，差异包含建模变化，不能直接解释为纯离散误差。实际设置前核对当前规格与后端支持，手册中的参数名不代表平台可写字段。

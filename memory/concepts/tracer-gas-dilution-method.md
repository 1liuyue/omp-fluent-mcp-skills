---
id: omp-public/concepts/tracer-gas-dilution-method
aliases: [气体示踪, 示踪剂, 示踪气, 示踪物, 示踪气体, 施密特数, 稀释比, 浓度均匀性, 相对标准差, tracer gas, gas tracer, schmidt number]
medium: gas
flow_domain: internal
kind: concept
title: 示踪气体稀释法流量标定原理与 CFD 组分模拟规范
stage: [L1, L3, L4]
tags: [tracer-gas, dilution, astm-e2029, iso-4053, species-transport, schmidt-number, calibration]
summary: 基于 ASTM E2029 / ISO 4053 的示踪气体质量守恒流量计算公式、理想示踪气体选型准则、Fluent 组分输运与湍流施密特数设置，以及下游充分混合 RSD 判据。
applies_to: [all]
---

# 示踪气体稀释法流量标定原理与 CFD 模拟规范

> 依据：ASTM E2029（Standard Test Method for Volumetric and Mass Flow Rate Measurement in a Duct Using Tracer Gas Dilution）、ISO 4053。

## 1. 质量守恒标定公式

在管道上游以已知稳定体积流量 $q_i$ 注入浓度为 $C_i$ 的示踪气体，在下游充分混合截面测得混合后平均浓度 $C_d$（背景本底浓度为 $C_b$），由示踪组分质量守恒可得管道主流体积流量 $Q$：

$$Q = q_i \, \frac{C_i - C_d}{C_d - C_b}$$

- 当注入流量极小（$q_i \ll Q$ 且 $C_d \ll C_i$）且本底浓度 $C_b \approx 0$ 时，常简化为 $Q \approx q_i \frac{C_i}{C_d}$；但正式工程标定与高精度 CFD 校核应保留完整公式。
- **核心前提**：
  1. 示踪气体在注入点与采样截面之间**无化学反应、无壁面吸附/冷凝损失**；
  2. 采样截面上示踪气体已达到**充分混合**（截面浓度均匀，否则单点/少点采样会引入严重偏差）。

## 2. 理想示踪气体五项选型准则

1. **化学惰性且非本底主成分**：不与主流介质发生反应，且在主流背景中浓度极低或稳定可测（如 $\mathrm{SF_6}$、$\mathrm{He}$、$\mathrm{CO_2}$ 视场景选用）。
2. **高检测灵敏度**：极低注入流量（ppm/ppb 级下游浓度）即可精确测定，从而避免注入射流扰动原流场。
3. **无毒、不可燃、安全环保**：满足现场工业卫生与环保排放法规要求。
4. **物性接近主流**：密度与主流相近有助于减少重力分层效应，加速湍流混合。
5. **抗干扰性好**：在常规气体分析仪（如红外、质谱、气相色谱）下不受水蒸气等共存组分交叉干扰。

## 3. Fluent 组分输运模拟与混合验证要点

1. **模型设置**：在收敛主流动场基础上开启 `Species Transport`（无化学反应），定义主流与示踪气体混合物；关注**湍流施密特数 $Sc_t$**（Fluent 默认 $0.7$，强烈影响下游横向混合速率，必要时需做 $Sc_t \in [0.5, 0.9]$ 敏感性分析）。
2. **注入扰动校核**：对比**注入示踪气体前/后**主流速度场与截面压力分布，确认微量注入不改变原管道流动结构。
3. **下游混合充分性判据**：沿程提取多个下游截面的示踪气体浓度相对标准偏差 $\mathrm{RSD}_C$：
   - 当采样截面 $\mathrm{RSD}_C$ 降至目标容差以内（通常 $\le 2\% \sim 5\%$，视标定精度要求），方可认为达到有效采样距离；
   - 若直管段较短导致单点注入混合不充分，可在 CFD 中对比多孔喷管/多点对冲注入方案以缩短混合距离。

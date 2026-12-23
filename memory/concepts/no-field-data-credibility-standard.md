---
id: omp-public/concepts/no-field-data-credibility-standard
aliases: [无实测, 无现场数据, 可信度, 模型确认, 不确定度, 网格无关性, 网格独立性, 网格敏感性]
kind: concept
title: 没有现场实测时，仿真结论能支持哪些决策？
stage: [L1, L4, L5]
tags: [vv, credibility, no-field-data, caveats, uncertainty, asme]
summary: 按用途检查输入、数值误差、对照证据与结论稳定性。明确缺失的现场数据和适用范围，不能单靠网格收敛、理论关联式或模型间一致性宣称现场验证通过。
applies_to: [all]
---

# 没有现场实测时，仿真结论能支持哪些决策？

先写明预测量、工况范围、允许误差和判断错误的后果。以下是项目审查清单。不能凭完成项数给模型授予统一的可信度等级。

## 先核验计算

1. 追溯几何、单位、物性、入口剖面和边界条件。区分实测值、推算值和假设，给出重要假设的变化范围。核查[物理简化](dimensionless-simplification-criteria.md)。
2. 核对[网格质量](../contracts/mesh-to-solve.md)、[近壁分辨率](yplus-wall-treatment.md)和[收敛及守恒](convergence-and-conservation.md)。用可解析的极限工况检查实现。例如在充分发展、光滑圆管牛顿流体层流中，达西摩阻系数为 $64/\mathrm{Re}$。
3. 对决策使用的每个量做[网格收敛与 GCI](grid-convergence-index.md)分析。瞬态计算还需分开检查时间步、初场影响和统计窗口。记录误差来源与无法估计的项。

## 再判断结果能否迁移

- 有相似实验时，逐项对照几何、无量纲数、边界条件和测量位置。用[剖面误差](velocity-profile-validation-metrics.md)量化差异。验证结论只覆盖有证据支持的量和范围。
- 改变关键输入、湍流模型及时间假设，报告方案排序有没有翻转。模型之间的差值可作敏感性证据。只有说明概率模型、相关性和传播方法，才能给出相应置信区间。
- 缺乏可比实测时，报告可复核的趋势、假设范围和结论失效条件。建议用最能区分候选模型的测点补测。不得把仿真值当成已校准的现场读数。

[ASME V&V 20](https://www.asme.org/codes-standards/find-codes-standards/standard-for-verification-and-validation-in-computational-fluid-dynamics-and-heat-transfer)关注特定确认点、变量与实验条件。如采用 [NASA-STD-7009B 表 9](https://standards.nasa.gov/sites/default/files/standards/NASA/B/1/NASA-STD-7009B-Final-3-5-2024.pdf)，须根据经验验证、参照对象相似性和工况覆盖程度逐项评估。仅凭是否有现场数据无法给出等级。

项目机械裁决最高为 `EVIDENCE-COMPLETE`，[物理签核](../contracts/verdict-and-grant-boundary.md)另行办理。

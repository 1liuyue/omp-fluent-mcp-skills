---
id: omp-public/selectors/turbulence-model-selector
aliases: [湍流模型, 湍流选型, 湍流模式, turbulence model]
kind: selector
title: 湍流模型和近壁策略怎么选
stage: [L1, L3]
tags: [turbulence, sst-k-omega, realizable-k-epsilon, laminar, selector]
summary: 结合流态、分离、曲率、传热目标和可用网格选择模型。区分稳态均值、非稳态统计和平台当前能执行的路线。
applies_to: [all]
---

# 湍流模型和近壁策略怎么选

1. 根据[特征尺度与无量纲数](../concepts/dimensionless-simplification-criteria.md)判断流态。确认层流条件可选层流模型。过渡流需要单独核查入口扰动、粗糙度和转捩，不能只看圆管经验分界。
2. 关注分离、逆压梯度、摩阻或传热时可先评估 SST k–ω，检查近壁分辨率。一般工程剪切流可对比 Realizable k–ε，按网格选择壁面处理。强旋流或显著各向异性时，考虑对比雷诺应力模型。
3. 明确[入口湍流强度](../concepts/turbulence-intensity.md)、长度尺度及[壁面 y⁺ 目标](../concepts/yplus-wall-treatment.md)。在可比网格上检查目标量对模型选择的敏感性。
4. 关注涡脱落、频谱或时变载荷时评估瞬态方法，验证网格、时间步和采样窗口。先检查平台支持范围，超出已验证路线时只给建模建议。

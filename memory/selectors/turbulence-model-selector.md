---
id: omp-public/selectors/turbulence-model-selector
aliases: [湍流模型, 湍流选型, 湍流模式, turbulence model]
kind: selector
title: 湍流模型选型决策树
stage: [L1, L3]
tags: [turbulence, sst-k-omega, realizable-k-epsilon, laminar, selector]
summary: 根据雷诺数、分离/逆压梯度、传热精度与壁面 y+ 预算选择合适的湍流或层流模型。
applies_to: [all]
---

# 湍流模型选型指南

1. **先做量级核算**：调用 `operating_scales` 计算 $Re$ 与 $Ma$。
   - 内部管道 $Re < 2300$（或平行板层流基准）→ 选 **Laminar**。
   - $Ma \ge 0.3$ → 必须评估可压缩性（理想气体 + 能量方程），严禁在恒密度等温假设下硬算。
2. **常规工程稳态湍流**：
   - 含流动分离、弯管二次流、逆压梯度或近壁传热 → 优先 **SST $k$-$\omega$**（推荐 $y^+ \le 1$ 充分发挥低雷诺数优势）。
   - 简单内部射流/管流且网格预算受限 → 可选 **Realizable $k$-$\varepsilon$ + Scalable/Enhanced Wall Treatment**（确保壁面避开 $5 < y^+ < 30$ 缓冲层）。
3. **非稳态涡脱落/频谱**：
   - 先稳态初始化获取初场，再切瞬态 **URANS / SBES / LES**，并检查 CFL 与时间步独立性。

---
id: omp-public/pitfalls/PF-SP0-TRANSIENT-VOLUME-INVENTORY
kind: pitfall
title: PF-SP0-TRANSIENT-VOLUME-INVENTORY
stage: [L3, L4]
tags: [pitfall, transient, sp0, conservation, reduction]
summary: 瞬态守恒需要独立的域内储量。按流体区对象取积分，用总焓与绝对压力分项核对总能，校验物理时间和内迭代收敛。
applies_to: [all]
severity: blocker
symptom_patterns:
- mass_kg_unavailable
- energy_j_unavailable
- missing_transient_storage_evidence
- missing_transient_energy_storage_evidence
- transient_conservation_imbalance
- transient_step_imbalance
- Invalid location input
code_patterns:
- volume_integral
- SpecificTotalEnthalpy
auto_action: inspect_transient_step_history
---

## 现象

Fluent 24.2 SP0 build 10192 与 PyFluent 0.45.1 联用时，传入有效的流体区名称字符串也可能触发位置校验 `ValueError`。名称可能与上层分组同名，不能凭名称推断该区属于流体或固体。求解器的边界通量仍然可读。

## 复核与处理

- 先核对冻结区名、类型和范围，再按名称从 `settings.setup.cell_zone_conditions.fluid` 取实际区对象。以对象列表传入 `fields.reduction.volume_integral`。
- 对固定域单流体工况，用 `Density` 积分质量。能量方程启用时，用 `Density * SpecificTotalEnthalpy - AbsolutePressure` 积分总能。保持双精度，并核对总焓参考与边界能量通量一致。
- 用 `omp-fluent reopen-check <case> <data> --inventory-only` 在临时副本上冷重载，不推进时间。核对体积、质量以及总能与两个独立分项积分之差。只有流体域参与测量。
- 记录起始时刻及各次采样的储量。逐步采样时，按实际离散格式做时间差分，再与同一时刻的有符号边界净输运核对。末步审计只覆盖对应时间窗。缺量时保留 `UNKNOWN`，不得从边界通量反推储量。任何一步内迭代未收敛都须单独披露。
- 对理想气体先从 `SV_H` 和温度确认焓参考。若焓增加常数 C，域内能量同时增加 CM，边界净输入增加 CΣṁ。闭合差随之改变 C(dM/dt − Σṁ)。检查这一项的量级，禁止用平移焓零点消除误差。
- 对比逐面 `SV_HEAT_FLUX` 与 `−SV_FLUX × Hₜ`。两者一致时，独立核实端口导热和黏性功是否包含在通量报告中。重构的梯度只能定位误差来源，不能回填为实测通量。压力基可压缩求解启用黏性耗散后须在切换时间格式及重载后复核活跃设置。

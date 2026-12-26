---
id: omp-public/pitfalls/PF-SP0-VOF-PHASE-BINDING
kind: pitfall
title: PF-SP0-VOF-PHASE-BINDING
stage: [L3, L4]
tags: [pitfall, multiphase, vof, sp0, phase, material, cutoff, backflow]
summary: SP0 的 VOF 主次相不能按域编号或名称顺序推断。用活动体积分数方程和出口回流设置交叉核对，再检查逐区材料与实际物性。隐式和显式截断值同值时保留映射待确认。
applies_to: [all]
severity: blocker
symptom_patterns:
- vof_phase_binding_unverified
- vof_phase_order_mismatch
- ambiguous_defaults
- vof_thread_zone_mismatch
code_patterns:
- vof_native
- vof_cutoff
- backflow_volume_fraction
auto_action: inspect_vof_phase_evidence
---

## 现象

在 Fluent 24.2 SP0 Build 10192 上重载双相 VOF 时，相域名称、域 ID、相序索引和实际材料各自独立。单相 Case 也可能存有 VOF 的默认变量。入口或出口可能为多个相保留了未激活的体积分数值。即使体积分数之和为 1，也无法证明两相采用了不同的材料。

## 复核方法

先用 `vof-native-check` 对比冻结规格与 Case/Data。仅在确认 VOF 激活、两相且未启用全相求解时，检查唯一 `vf-<相名>` 方程和压力出口唯一活动的体积分数条件是否指向同一次相。不得将读取失败解释为未激活。回流组成按相名核对，主次相顺序单独判定。

按网格区域 ID、区域名与相域 ID 核对 `Thread Variables` 中的流体材料，再用 `SV_DENSITY` 和 `SV_MU_LAM` 全分片核对常物性。文件记录与实时设置分开保存。活动会话的材料字段不可读时保留未确认。

只有在隐式形式确认后才比较 `vof/implicit-low-limit`。若与显式默认值相同且缺乏独立证据，保留 `ambiguous_defaults`。禁止用显式滤波设置代替隐式模型截断值，也不能从初始化文件中最小正体积分数反推限值。

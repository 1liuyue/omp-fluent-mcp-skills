---
id: omp-public/pitfalls/PF-SP0-CAD-EXTRA-WALL
kind: pitfall
title: PF-SP0-CAD-EXTRA-WALL
stage: [L2, L3]
tags: [pitfall, sp0, watertight, topology, wall]
summary: Watertight 导入带命名选区的 CAD 时可能额外生成未命名壁面，建网质量达标后仍须逐区对照求解规格。
applies_to: [all]
severity: blocker
symptom_patterns:
- Loaded boundary_zones does not match frozen bindings
- mesh_boundary_mismatch
code_patterns:
- boundary_zones
auto_action: inspect_mesh_topology
---

## 现象与处理

Fluent 24.2 SP0 建网可以同时保留 CAD 命名壁面和带数字后缀的独立壁面。核对 `selected.json`、网格哈希、边界区域类型、面积、面数与形心。满足建网所需的区域子集并不能证明求解边界覆盖完整。

出现额外边界时先停止求解，确认物理含义。需要增加边界条件时，按已提交网格的哈希登记新输入，另立求解 Run，重新预览和申请授权。禁止删除未知边界或修改已冻结快照。

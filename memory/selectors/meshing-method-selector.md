---
id: omp-public/selectors/meshing-method-selector
aliases: [网格划分, 划分网格, 网格方法, 多面体网格, 网格选型]
kind: selector
title: 三种正交网格划分方法选型指南
stage: [L2]
tags: [meshing, mesh-method, watertight, poly-hexcore, gmsh, external-mesh, selector]
summary: 在 fluent-watertight-polyhexcore、gmsh-hxt-bl-poly 与 external-mesh-import 三种正交方法间按几何与许可条件择优选择。
applies_to: [all]
---

# 三种正交网格划分方法选型

| 方法标识 | 适用场景 | 优势 | 关键约束 |
| --- | --- | --- | --- |
| `fluent-watertight-polyhexcore` | 常规 3D 密闭流体域且有本机 Fluent 许可 | 边界层棱柱 + 六面体核心精度高、原生命名选择友好 | 必须先清非 ASCII STEP；用 `InsertCompoundChildTask` 与 `task._task.Arguments` |
| `gmsh-hxt-bl-poly` | 无 Fluent Meshing 许可或需脚本化离线批处理 | 零许可离线生成四面体+边界层，再经 `fluent_poly_ingest.py` 转多面体 | 遵循 Gmsh AGPLv3 开源提示；入求解器后必做多面体转换与质量核验 |
| `external-mesh-import` | 已有 ICEM / Ansys Meshing / 第三方成熟 `.msh.h5`/`.cgns` | 复用高质结构化/扫掠网格，省去重划成本 | 必先做 `audit_mesh_h5` 核查 `bbox_raw`、`coord_unit` 与乱码区名 |

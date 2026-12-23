---
id: omp-public/selectors/meshing-method-selector
aliases: [网格划分, 划分网格, 网格方法, 多面体网格, 网格选型]
kind: selector
title: 三种受控网格路线如何选
stage: [L2]
tags: [meshing, mesh-method, watertight, poly-hexcore, gmsh, external-mesh, selector]
summary: 从输入类型、几何、单元预算和可用软件选择网格生成或导入路线。Gmsh 的离线生成与 Fluent 转换分别核查，外部网格按支持格式导入。
applies_to: [all]
---

# 三种受控网格路线如何选

先检查 v2 规格、输入单位、边界角色和资源预算。三条路线均要核查[网格质量](../concepts/mesh-quality-standards.md)。选择方法本身不能保证单元正交性。

| 方法 | 适用条件 | 还需检查 |
| --- | --- | --- |
| `fluent-watertight-polyhexcore` | 已确认的单个三维流体域 STEP | Fluent Meshing 能力、区域命名、面选择歧义及边界层间隙 |
| `gmsh-hxt-bl-poly` | 适合平面开口与局部尺寸控制的 STEP | Gmsh 可离线生成初始网格，后续 Fluent 多面体转换和质量实测需要相应能力与许可 |
| `external-mesh-import` | 已登记、坐标为米的 Fluent `.msh` 或 `.msh.h5` | 生产工具、拓扑、区域名称、单位、边界类型及原生报告 |

冻结后如需换路线，按新运行重新预览和授权。不能直接使用预览文件或失败目录。转入求解见[放行条件](../contracts/mesh-to-solve.md)。

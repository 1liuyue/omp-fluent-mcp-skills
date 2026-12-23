---
id: omp-public/presets/mesh-profiles
kind: preset
title: 物理工况网格质量预设（MeshProfile）
stage: [L2]
tags: [mesh, preset, orthogonal-quality, skewness, profile]
summary: 与 omp_platform.meshing.MESH_PROFILES 严格对应的 4 套标准网格质量门禁预设。
applies_to: [all]
---

# `MeshProfile` 预设清单

| Profile 名称 | `min_orthogonal_quality` | `max_skewness` | `max_aspect_ratio` | 适用场景 |
| --- | --- | --- | --- | --- |
| `internal-steady-rans` | `>= 0.10` | `<= 0.90` | `N/A`（边界层放宽） | 常规内部稳态 RANS 流动 |
| `external-aero-bl` | `>= 0.05` | `<= 0.95` | `N/A` | 外流空气动力与薄边界层 |
| `cht-solid-fluid` | `>= 0.10` | `<= 0.90` | `N/A` | 流固共轭传热 |
| `laminar-channel` | `>= 0.20` | `<= 0.80` | `<= 100` | 层流基准与解析解验证 |

所有预设都要求 `min_cell_volume` 为有限正数。零、负数和非有限值均为 `BLOCKED`，缺失时该项为 `UNKNOWN`。

具体判定见[网格转入求解的条件](../contracts/mesh-to-solve.md)。含多面体时，按 `max(1 - min_orthogonal_quality, max_skewness)` 与表中偏斜度上限比较。

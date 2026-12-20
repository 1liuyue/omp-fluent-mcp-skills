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

所有预设均强制 `allow_non_positive_volume = False`（负/零体积一律 `BLOCKED`）。

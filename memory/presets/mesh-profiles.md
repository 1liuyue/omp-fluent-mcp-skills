---
id: omp-public/presets/mesh-profiles
kind: preset
title: 物理工况网格质量预设（MeshProfile）
stage: [L2]
tags: [mesh, preset, orthogonal-quality, skewness, profile]
summary: 按物理工况与建网路线选择 MeshProfile，区分内流稳态 RANS、外流薄边界层、共轭传热、层流通道和 FTM 脏几何。门禁按冻结预设和本次实测检查网格质量。
applies_to: [all]
---

# 按工况选 `MeshProfile`

| 工况 | 预设 | 确认适用性 |
| --- | --- | --- |
| 常规内流稳态 RANS | `internal-steady-rans` | 按目标壁面处理核对近壁分辨率 |
| 外流薄边界层 | `external-aero-bl` | 关注拉伸方向、边界层连续性与梯度 |
| 流固共轭传热 | `cht-solid-fluid` | 核对流体域、固体域和耦合界面 |
| 层流通道 | `laminar-channel` | 还须实测最大纵横比 |
| 容错脏几何 | `ftm-dirty-geometry` | 核对 FTM 路线、区域识别与封闭性 |

预设描述质量要求，不保证建网路线支持该模型。冻结前先核对[路线能力](../selectors/meshing-method-selector.md)；冻结后查看本次预设，不按实测结果反选标准。阈值示例与交接回执见[网格转入求解的条件](../contracts/mesh-to-solve.md)。

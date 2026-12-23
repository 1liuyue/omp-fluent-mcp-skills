---
id: omp-public/concepts/mesh-quality-standards
aliases: [网格质量, 正交质量, 负体积, 负容积, 最小正交, negative volume]
kind: concept
title: 网格质量达标标准与诚实单位规则
stage: [L2]
tags: [mesh, orthogonal-quality, skewness, aspect-ratio, bbox-raw]
summary: 网格质量门禁按物理工况 MeshProfile 参数化；负体积硬阻断，未确认单位的包围盒一律记为 bbox_raw + coord_unit=unknown。
applies_to: [all]
---

# 网格质量达标标准

## 1. 不可妥协硬底线

- **最小单元体积 `min_cell_volume <= 0` 或非有限数**：立即 `BLOCKED`，严禁进入求解阶段，必须回退网格修复。
- **乱码区域名 `____`**：触发 `PF-MESH-NONASCII-STEP`，必须先对源 STEP 生成 ASCII 净化副本再重划。
- **坐标单位诚实性**：HDF5 网格在未确认物理单位前，严禁将原始包围盒命名为 `bbox_m`；必须输出 `bbox_raw` 与 `coord_unit="unknown"`。

## 2. 分工况 `MeshProfile` 阈值参考

- `internal-steady-rans`：`min_orthogonal_quality >= 0.10`，`max_skewness <= 0.90`，`max_aspect_ratio` 不作一刀切硬阻断（边界层高纵横比允许）。
- `external-aero-bl`：`min_orthogonal_quality >= 0.05`，`max_skewness <= 0.95`。
- `cht-solid-fluid`：`min_orthogonal_quality >= 0.10`，`max_skewness <= 0.90`，且需核查多固体界面 `slit_interior_between_diff_solids`。
- `laminar-channel`：`min_orthogonal_quality >= 0.20`，`max_skewness <= 0.80`，`max_aspect_ratio <= 100`。

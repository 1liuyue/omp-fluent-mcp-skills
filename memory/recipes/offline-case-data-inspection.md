---
id: omp-public/recipes/offline-case-data-inspection
kind: recipe
title: 零许可离线 Case/Data 快速巡检配方
stage: [L0, L4]
tags: [offline, case, data, hdf5, inspection, zero-license]
summary: 优先采用零许可离线路由（STEP 审计 -> HDF5 网格检查 -> 场归约与统计），仅在必须实时求解或补算时启动 Fluent。
applies_to: [all]
---

# 零许可离线巡检路由

1. **几何预检**：调用 `audit_step_file` 检查 ISO-10303-21 头、长度单位、实体统计与 `PF-MESH-NONASCII-STEP`。
2. **网格体检**：调用 `audit_mesh_h5` 读取 `bbox_raw`、`coord_unit`（未确认即 `unknown`）及乱码区域名 `PF-MESH-NONASCII-STEP`。
3. **场数据统计**：使用 `sample_vector_rows`（先切片再 `.tolist()`，保留全部矢量分量）与分块 `finite_stats`（诚实报告 `nan_count`/`inf_count`）。
4. **日志增量读取**：Windows 平台 Fluent transcript 一律按 `gbk` 增量解码（`IncrementalTranscriptReader`）。

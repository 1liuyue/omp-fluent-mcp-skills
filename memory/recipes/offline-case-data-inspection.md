---
id: omp-public/recipes/offline-case-data-inspection
kind: recipe
title: 零许可离线 Case/Data 快速巡检配方
stage: [L0, L4]
tags: [offline, case, data, hdf5, inspection, zero-license]
summary: 零许可离线检查 Case/Data、STEP 几何、HDF5 网格、场数据统计与日志。只读复核现有证据，不启动 Fluent，不把散装文件当成受控终解。
applies_to: [all]
---

# 零许可离线巡检路由

按现有资料选用只读入口，缺项列为未知。不要为巡检创建 Run、切换阶段或补算。CLI `mesh-check`、`reopen-check` 会启动 Fluent，不是离线检查。

1. **已有 Run**：`run_status` 给出摘要；完整复核用 `case_inspect(run_dir=..., verify_hashes=True)`。分开报告文件完整性、来源与当前 `assessment`。散装文件或外部导入不能补出受控求解历史。
2. **几何与网格**：`geometry_audit(step_path=...)` 检查 STEP 文件头、长度单位、实体及非 ASCII 风险。`mesh_audit(h5_path=...)` 核对区域名和 `bbox_raw`，单位未确认时保留 `coord_unit="unknown"`。受控交接另查[本 Run 回执](../contracts/mesh-to-solve.md)。
3. **场数据**：MCP `field_extract(values=..., sample_limit=5)` 接收有限数值数组，不是文件路径。大场在本地用 `omp_platform.post` 的 `sample_vector_rows` 保留完整矢量分量，`finite_stats` 分块统计并报告 `nan_count`、`inf_count`，不将非有限值填零或传给 MCP。
4. **日志与收支**：用 `parse_fluent_trn` 逐行读取稳态 Fluent transcript，核对编码、迭代号和异常值。增量读 Windows GBK 日志时用 `IncrementalTranscriptReader`。只有残差时仅报告趋势；有 Run 时用 `flux_audit(run_dir=...)` 对账，手填观测量不代替受控证据。

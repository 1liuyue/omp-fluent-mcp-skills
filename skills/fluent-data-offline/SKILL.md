---
name: fluent-data-offline
description: 零许可离线 Fluent 几何/网格/场数据巡检、内存安全向量采样、分块统计与规格对账，绝不启动 Fluent 或消耗许可。
---

# fluent-data-offline

## When to use

- 在未安装 Fluent 或不消耗实时许可的前提下，审计 STEP 几何、HDF5 网格、已保存运行产物或提取截面场统计。
- 对已有仿真结果进行独立复算、误差对账或离线报告生成。

## When not to use

- 需要实时启动 Fluent 划分网格、修改边界或继续迭代求解（请使用 `fluent-sim-flow`）。

## Available MCP capabilities

- 只读工具（跨层随时可用）：`env_probe`、`memory_query`、`run_status`、`case_inspect`、`geometry_audit`、`mesh_audit`、`field_extract`、`flux_audit`、`validation_audit`、`figure_audit`。

## Execution workflow

比较新旧停止策略时，先核对冻结规格、回执及每批记录的哈希和真实迭代号。按同一控制阶段回放，使用已保存的通量与监控量。报告旧停止点、新判据首次满足点、各目标量差值与守恒误差。记录不足时不外推停止点。旧终值仅作迭代差异参照，解析解或实测精度另列。不得把离线节省的步数写成实测加速比。

单阶段受监控 Run 可用仓库 `scripts/replay_convergence.py` 只读回放。按 `incidents` 对照首次触发步号、具体失败项、自动召回编号及历史决策。分开记录停滞、振荡、假收敛风险和证据不足。未核实的缩放标为条件性比较。恢复、重启、换阶段后重建窗口，禁止把不同时段拼成连续曲线。

只有稳态 transcript 时，先确认每一列及阈值，调用 `parse_fluent_trn` 或回放脚本的 `scan_transcript` 逐行检查原值。阶段或数值设置变化应分开处理。缺乏同批收支和工程监控量时，仅报告趋势候选，假收敛和停止结论均不可判。不得把可控注入样本混入实测统计。

对每个已有 Run 单独调用 `memory_query(mode="l1", stage="L4", run_dir=...)`，按需读取守恒或加权规则正文。只有散装文件时省略 Run 参数，用物理量和工况描述检索。保持只读，不为查卡新建 Run 或切层。卡片只能解释方法，不能代替磁盘证据。核对历史取舍可用 `memory_query(mode="history", run_dir=...)`，不得因审计而写报告、采纳记录或候选。

1. **只读巡检运行台账**：调用 `case_inspect(run_dir=..., verify_hashes=True)` 获取阶段文件统计、Run DAG 血缘与终产实时 SHA-256。
2. **几何与网格离线审计**：调用 `geometry_audit(step_path=...)` 检出非 ASCII 隐患；调用 `mesh_audit(h5_path=...)` 读取 `bbox_raw` 与 `coord_unit`（未确认单位一律保持 `unknown`）。
3. **内存安全场采样与 CFF/日志硬防错**：调用 `field_extract(values=..., sample_limit=5)` 获取不截断矢量分量的采样与分块 `finite_stats`（诚实报告 `nan_count`/`inf_count`）；离线读 HDF5 多片面场/壁面 `y+`/2D `SV_Y`、单元质心与 Windows GBK `.trn` 日志必须使用 `omp_platform.post` 专用函数（`read_cff_face_field_merged`、`extract_wall_yplus_stats`、`read_cff_sv_y`、`reconstruct_cff_cell_centroids`、`parse_fluent_trn`），禁止裸用 `vtkFLUENTCFFReader` 读 2D `SV_Y` 或仅读单片面场。其中 `parse_fluent_trn` 采用逐行流式读取并将 `NaN`/`Inf` 残差行直接标为 `diverged`，`reconstruct_cff_cell_centroids` 对零面孤立单元诚实返回 `NaN`（下游统计/绘图须用 `np.isfinite` / `np.nanmean` 过滤，绝不填 `0`）。
4. **物理对账与验证**：调用 `flux_audit(...)` 与 `validation_audit(mode="yplus"|"gci"|"field_coverage", ...)` 输出机械裁决。

5. **需要出图时**，向 `journal-figure` 提供来源摘要、字段和单位依据、测面方向、网格连通关系、加权规则、原始范围与缺项。指出孔洞、薄壁、介质界面及不应平滑的突变。统计与守恒始终使用原始数据，展示插值独立记录。区分可读的外来文件和有冻结图件计划的受控 Run。只读复核止于数据与审图结论，不调用写工具。

## Failure handling

- 若缺少可选依赖（如 `h5py`），诚实报告 `unavailable` 与 `UNKNOWN`，绝不伪造 `0` 或通过结论。
- 禁止在本 Skill 流程中调用 `connect`、`cfd_transaction` 或 `solve_control`。

## Completion criteria

- 所有源文件保持只读且哈希未变；输出带 SHA-256 溯源的统计表与明确局限性说明。

## Example tool calls

```mcp-tool-example
field_extract(values=[[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], sample_limit=1)
validation_audit(mode="yplus", yplus_values=[0.4, 0.8, 1.1], wall_treatment="low_re")
```

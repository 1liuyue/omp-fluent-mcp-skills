---
name: fluent-data-offline
description: 不启动 Fluent 的已有材料核验。用于结果、签核时效、记忆历史、研究分母、稳态日志与瞬态统计的独立复核，STEP、网格、Case/Data 离线读取、分块复算或明确要求的外部导入。另要成图时辅以 journal-figure。作业控制、事务处置和补交付用 fluent-sim-flow。
---

# fluent-data-offline

## When to use

先分清核查对象。原始文件快查由主会话做，既有结果的独立复核交 Reviewer。默认只读、零许可；只分析用户指定的资料，不遍历其他项目。只解释已给回执时不额外读盘。

## When not to use

规划新任务、操作 Job、修改几何、求解、原生检查或补写受控报告转 `fluent-sim-flow`。仅审图用 `journal-figure`。不要为只读核查申请权限、建 Run、切层、修复投影、写报告或生成候选。

## Execution workflow

只走直接回答问题的分支，不做整套巡检。

- **现有 Run**：查 `case_inspect(run_dir=..., verify_hashes=True)`。`run_status` 只给摘要；投影和历史结论不代表当前有效。分开核对文件来源、`final_integrity.controlled`、哈希、事务与 `assessment`。只问签核时查历史主体与当前依据，不补做图件、守恒或报告检查。独立人工签核缺身份或锚点时保留历史、当前未证；Reviewer 不代签。
- **停止点或整组验收**：按冻结版本和原始批次回放，必要时 `flux_audit(run_dir=...)`，不传外报值替代观测。区分联合未过与缺证不可判；瞬态推进到目标时间不代表统计窗口充足。按完整计划列未选、缺失、失败、合格和可比点。核对共同种子、工况、窗口与各适用判据，不能只统计成功点。`validation_audit` 依问题选 `yplus`、`gci` 或 `field_coverage`。
- **日志**：用 `omp_platform.post.parse_fluent_trn` 流式读原值，注意列、Windows GBK、发散与换段。仓库内可用 `scripts/replay_convergence.py` 回放单阶段监测或用 `scan_transcript` 筛趋势。换设置、恢复或重启分段，不拼窗口。不明缩放仅条件比较。无同批收支或工程量就不能证明联合收敛。比较策略应报告实际步号、目标量差异和缺项，不把推算步数写成实测加速。
- **原始数据**：STEP 用 `geometry_audit(step_path=...)`，HDF5 网格用 `mesh_audit(h5_path=...)`。单位不明保留 `bbox_raw`、`coord_unit="unknown"`。核对 Case/Data 配对及场覆盖。用 `omp_platform.post` 的 `read_cff_face_field_merged` 合并多片面场，`extract_wall_yplus_stats` 读壁面，二维组分用 `read_cff_sv_y`，不用 VTK 猜。`reconstruct_cff_cell_centroids` 是近似值，孤立单元缺失应标明。有限小样本用 `field_extract` 保留向量；大场本地分块 `finite_stats`，报 `nan_count`、`inf_count`，不向 MCP 传非有限值。
- **记忆历史**：只查 `memory_query(mode="history", run_dir=...)`，分清推荐、取舍声明、调整回读、候选与审查。若另需方法，限定本 Run 查 `l1` 再按需 `l2`；无 Run 不借别的项目。推荐不是采纳，模拟回读不是实测，也不能自动公开。
- **仅在明确要求登记时**：这是写操作，不在只读审查内。执行方用 `omp-fluent ingest-run <新Run> --cas <Case>`，按实有文件加 `--dat <Data>`、`--trn <日志>`，再核新 Run 来源。外部文件可读不等于有受控求解、收敛或签核历史。

## Failure handling

遇缺依赖、摘要冲突、事务或发布未决，注明原因与不再支持的主张；证据不明报 `UNKNOWN`，不填零。禁止连接、操作作业或调用 `mesh-check`、`reopen-check`、`doctor --check-license`。

## Completion criteria

给出来源摘要、单位和适用范围。分别回答“证据是否足以判定”和“数值是否达标”：回放充分也可以明确证明失败。图件或报告失效单列。交图时附原始范围、权重、切面方向、连通与间断位置；显示插值不参与统计。

## Example tool calls

```mcp-tool-example
field_extract(values=[[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], sample_limit=1)
validation_audit(mode="yplus", yplus_values=[0.4, 0.8, 1.1], wall_treatment="low_re")
```

# 离线算例读取探针语义（阶段 2B 迁移说明）

`omp_platform.case_reader_fast.inspect_case_fast` 保留原有快路径与字段名，但子探测结果改为显式状态：

- `probes.<name>`：`state` 为 `available` / `empty` / `unsupported` / `read_error`，并记录 `returned_count`、`truncated`；仅在读取成功且总量已知时给出 `total_count`。
- 顶层 `status`：任一子探测为 `read_error` 时返回 `partial` 并附 `warnings`；只有 `unsupported` 或真实空集时保持 `ok`。
- 读取失败的顶层集合字段（`surfaces`、`input_parameters`、`output_parameters`、`rp_vars_sample_keys`、`time_metadata`、`face_variables`、`cell_variables`）返回 `null`，不再伪装成 `[]` 或 `{}`。
- `surfaces` 仍按 `max_surfaces` 截断，但 `surface_count` 改为已知总量（不可知时为 `null`）；截断时同时参考 `probes.surfaces.returned_count/truncated`。
- `phases` 明确写入结果；无可用相时 `primary_phase` 为 `null`、`phase_selection.selection` 为 `none`，不再假设 `phase-1`，面/单元变量探测标为 `unsupported`。
- 现有调用方（compat/toolkit `inspect_saved_case`、`guarded_run` 基线盘点）继续读取原字段；若读取到 `status="partial"` 应检查 `probes` 与 `warnings`，不要把 `null` 当作空集合。

未启动 Fluent，不占用许可。真正的多相样本读取仅在合成对象上验证，待持证阶段补充真实样本。

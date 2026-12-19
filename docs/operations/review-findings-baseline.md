# 审查问题基线矩阵（2026-12-19）

基线：`main@5e64a072e937dfd03ebfcaeecef0782a22349c31`。回归测试：`packages/omp-fluent-mcp/tests/test_review_f1_f6_baseline.py`（纯合成输入，无 Fluent、无许可、无仓库写入）。

## 发现 → 阶段 → 测试

| ID | 现象（基线行为；阶段 1A 起 F1、阶段 1B 起 F2、阶段 2A 起 F3、阶段 2B 起 F4、阶段 3 起 F5、阶段 4 起 F6 已翻转为修复后断言） | 修复阶段 | 回归测试 |
| --- | --- | --- | --- |
| F1a | 4 个计划 ID 仅 2 个匹配仍返回 `EVIDENCE-COMPLETE`，结果无覆盖率字段 | 1A | `F1FieldCoverageBaseline.test_unmatched_planned_ids_still_report_evidence_complete` |
| F1b | CFD 重复 ID 静默取最后一个值 | 1A | `F1FieldCoverageBaseline.test_duplicate_cfd_id_rejected_by_default` |
| F1c | 无 ID/坐标时隐式按较短表截断 | 1A | `F1FieldCoverageBaseline.test_row_pairing_truncates_to_shorter_table` |
| F1d | 实测近零值相对误差放大到 1e8% 并判 `FAIL` | 1A | `F1FieldCoverageBaseline.test_near_zero_measured_value_explodes_relative_error` |
| F2 | 改配方色标/面板内容或缺少渲染成品后旧清单仍 `submission_ready=true` | 1B | `F2FigureAcceptanceBaseline.test_recipe_or_artifact_change_stales_bound_checklist` |
| F3 | 重跑 `setup` 清空 license/DPF/Workbench/pvpython 并重置 policy/tool_profile | 2A | `F3SetupOverwriteBaseline.test_second_setup_without_optional_flags_resets_values` |
| F4a | 子探测抛错/无相时返回 `status=ok` 与空列表、`surface_count=0` | 2B | `F4CaseReaderBaseline.test_read_errors_report_ok_and_empty_collections` |
| F4b | 面列表截断后 `surface_count` 仅报截断长度 | 2B | `F4CaseReaderBaseline.test_surface_count_reports_truncated_length` |
| F5a | 同键并发冷启动产生两个 worker | 3 | `F5WorkerPoolBaseline.test_same_key_concurrent_cold_start_spawns_two_workers` |
| F5b | 持有请求锁的忙 worker 被过期淘汰关闭 | 3 | `F5WorkerPoolBaseline.test_busy_worker_is_evicted_while_request_lock_is_held` |
| F5c | 池键不区分运行环境 | 3 | `F5WorkerPoolBaseline.test_pool_key_ignores_environment` |
| F6a | 恒零监控量 `UNKNOWN`、恒非零 `MET`、断档 `UNKNOWN`、守恒超限 `UNMET` | 4 | `F6HealthBaseline.test_monitor_zero_and_nonzero_and_gap` |
| F6b | 未提供 `mass_relative_error` 的 criteria 恒被拒绝（`health.py:33-35`） | 4 | `F6HealthBaseline.test_criteria_without_mass_relative_error_is_rejected` |

阶段 4 修复 `validate_criteria` 的 mass 键恒真缺陷；monitor 判据支持 `rel_tol`/`abs_tol`/`reference_scale`/`unit`（数值写法保持兼容），近零量按声明的绝对容差或参考尺度判定，尺度不足保持 `UNKNOWN`；结果显式标注 `physical_signoff=false`。

阶段 3 将 warm worker 池改为 `STARTING/IDLE/BUSY/DEAD` 状态机：同键单启动并共享失败结果、忙进程不淘汰、空闲 TTL 回收、按身份丢弃、崩溃重建、并发上限与空闲 LRU 腾位、非敏感运行配置指纹入池键；排队/启动/执行共享总预算，超时不再盲重试一次性进程。

阶段 2B 新增 `probes` 结构化状态与 `partial` 顶层状态，失败字段返回 `null`，`surface_count` 报已知总量，`primary_phase` 不再默认 `phase-1`；迁移说明见 [case-reader-semantics.md](case-reader-semantics.md)。

阶段 2A 将 `setup` 改为合并更新，新增 `--dry-run` 脱敏预览（无文件/目录副作用）、`--clear` 显式清空与 `--reset` 重置；写入失败保持旧配置。

阶段 1B 新增 `review_subject` 绑定（run revision、规范化配方摘要、面板 ID、成品摘要），`qa/acceptance.json` 历史不被改写；未绑定清单标 `UNVERIFIED`，变更标 `STALE`；机器 QA 与人工清单分离。

阶段 1A 新增 `tests/test_l4a_field_coverage.py`，覆盖计划点/面积覆盖率、重复 ID、显式预览、坐标预排序与重复坐标、近零绝对容差/参考尺度、越界与非有限值、Demo 04 两环带面积比与 L4a 回执投影。

## 未验证项

- 未启动 Fluent、未占用许可、未进行真实 Windows worker 性能对比、未现场验证 Codex。
- 图件审核完整交付链路（渲染→QC→清单→报告→导出）是否另有版本兜底，在阶段 1B 单独验证。

## 运行方式

```powershell
$env:PYTHONPATH = "<worktree>\packages\omp-fluent-mcp\src"
& .venv\Scripts\python.exe -m unittest packages.omp-fluent-mcp.tests.test_review_f1_f6_baseline -v
```

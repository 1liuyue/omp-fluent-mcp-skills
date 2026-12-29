# 终解已提交后：核验、补交付与清理

## 判断现在能交付什么

用 `case_inspect(run_dir=r, verify_hashes=true)` 或 `omp-fluent inspect-artifacts <run_dir> --verify-hashes`。先看 `command_outcome.contract`、`met`、`reason_codes`，再读 `assessment.scope`、`purpose`、`verification_depth`、`validity`。`summary` 不是 `full`；`basis_changed` 时先重新读取，不能引用过期结论。

- `execution` 和 `transaction_integrity`：核 Job 与终态事务，或无 Job 时的直接事务。核 `solve/final/` 的 Case、Data 和 `reload-receipt.json` 是否同组提交，回读 `setup_snapshot`。`final_integrity.verdict` 只评已登记文件，还要看 `origin`、`controlled` 和 `provenance`。`published` 可能是外部导入，`legacy_bound` 只证明旧绑定可核，`unchecked` / `registration_only` 不证明受控。外部材料按任务用 `omp-fluent ingest-run <独立Run> --cas <case> --dat <data> --trn <日志>` 登记可得文件，不混入受控 Run。
- `numerical` 和 `evidence`：实际停止原因、失败项与缺项分列。`rejected` 可与 `complete` 并存；缺失不等于零，矛盾证据不能算通过。按[验证](validation.md)报告独立对照、无实测的假设和适用域，未证实现场精度时仅表述有证据的趋势、相对排序或保守预设计。
- `delivery` 和 `physical_signoff`：产物齐全、机械资格、人工决定分开。`eligible` 不是签核；只在决定为通过且 `signed`、`validity=current` 时按绑定范围引用。旧签核 `stale`、`invalid` 或 `unverified` 保留历史，不作当前结论。

## 只补缺失交付

1. Worker 的 `evidence_error`、`delivery_error`、`cleanup_error` 分别记录验收、交付与退出或结算问题；求解已提交不重跑。若本轮只补交付，先查 `run_status` 确认无未决事务或急停，再按计划直接补图/补报告；只读复核不修复。
2. 对照冻结 `figures` 与 `journal-figure`，补计划内图件。`figure_render` 看 `image_rendered` 和真实清单；`explore-` 配方不算计划成图。`figure_audit(manifest_path=manifest)` 核清单，单图另用 `figure_audit(figure_path=image)`，不能同时传两种路径。再目视核视角、色标、单位、原值、插值和可读性。无图件计划的监控或瞬态监控也要报告，不另造图片要求。
3. 图件更新后再 `report_build(run_dir=r)`；有真实取舍按[记忆记录](memory-flywheel.md)传 `memory_decisions`。核 `report_path`、`artifact`、`overall_verdict` 和 `memory_learning`。普通 CLI `omp-fluent build-report <run_dir>` 可生成报告但不自动提取候选。允许诊断报告披露失败或缺图；不能据此宣布交付齐全。
4. `omp-fluent build-report <run_dir> --check` 查 `status`、`sync_errors`、`figure_hash_audit` 及适用事件链。现代报告的 Gate、产物、记忆区是签发时快照，当前状态另查台账。科研导出另用 `omp-fluent research-report --verify --out <目录>` 核导出清单、文件和格式。最后完整复核 `assessment.delivery`。
5. 需更新门禁时，核 `assessment.gates` 后用 `approve_gate(run_dir=r, gate_id=g, verdict=v, reason=why)`。仅 `environment`、`inputs`、`solve_integrity`、`delivery`；`mesh_quality` 不是 Gate。按客观证据如实填 `UNKNOWN`、`N/A`、`FAIL`、`BLOCKED`、`EVIDENCE-COMPLETE`、`PASS` 或 `FAIL-ACCEPTED`；未满足冻结输入、事务完整性、数值/交付证据条件时一律由台账阻断。

## 安装中断、投影与退役

先 `omp-fluent audit-run <run_dir>`。仅投影不一致且任务包含维护时用 `rebuild-projections <run_dir>`；`superseded` 等当前提交结束再重建。`publication_pending` 用 `recover-publication <run_dir>` 撤回未提交安装，检查 `restored`、`unresolved` 再审计。冲突、备份损坏、人工修改或未登记报告均先保留现场；获准重建时另存并移开人工原件。文件补偿不核销 Saga，也不证明外部退出。

仅明确要求清理时先 `cleanup_run(run_dir=r, dry_run=true)`。读 `reasons`、`interrupted_cleanup`，保护可续接组、恢复最佳点、测量窗口与派生引用。外部占用、未决或身份不明即停；确认范围且有 `deliver` 后才以相同保留参数 `dry_run=false` 退役。中断后重新预览并核对删除回执，不手删检查点或锁文件。

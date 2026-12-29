# 先分清数值异常、失联、暂停和追加计算

只读诊断先取 `run_status(run_dir=r)`、`solve_monitor(run_dir=r)` 和 `recovery_diagnose(run_dir=r, symptom=s)`。保留 Run、Job、事务、尝试号、最后实际步号和停止原因。只读任务到诊断和可行下一步为止，不写入、不重跑。

## 数值异常

- `negative_cell_volume`、`nan_or_inf`、负残差、`license_lost`、`mesh_topology_corrupt`、`physics_assumption_change` 或已 `halted`：立即停止试错，保留最后可信检查点。不能借重启、换 Run、改物理或放宽守恒和验收条件继续。
- 对照[同窗证据](convergence.md)、`diagnosis.memory` 的首次触发步号和脱敏报错。`oscillation`、`false_convergence`、`divergence` 或并发信号先复核边界、缩放、采样与守恒，不能改称停滞。`action=review_only`、`persisted=false` 均不是已调参。
- **仅核对冻结停滞步骤**：确认有有效检查点后，调用 `recovery_diagnose(run_dir=r, symptom="stagnation", stage_index=i, current_residual=ratio, has_valid_checkpoint=true)`。`i` 是从零开始的求解阶段，不是工作流层；`ratio` 取触发批次的实测残差比，省略 `proposed_changes`。核对 `memory.next_step`、`memory.frozen_worker_step`、`remaining_attempts` 和冻结 `monitor.recovery`。缺证、无计划或无余额不猜控制值；诊断本身不耗次。
- Worker 按原策略判断是否触发，核对所有权、`solve` 与 `recover`、同耦合下已实测的同参数和值、有效检查点和完整试验窗口预算。每次只改 `urf_pressure` 或 `urf_momentum` 一项；AI 不重复提交恢复补丁。记录的尝试回滚后也计入。查 `methods.recoveries`、回读和 `trial_ratio_before` / `trial_ratio_after`；窗口不足、未改善、授权失效或预算耗尽停止。回读相符不证明收敛，补偿未证实按中断处理。

## 中断：分别确认事务、作业与外部退出

| 观察 | 安全下一步 |
| --- | --- |
| `pending` / `monitor_pending` | 监控原所有者，不抢占、不换键。`paused` 在线暂停仍由原 Worker 续租，任务允许继续时用 `solve_control(run_dir=r, action="resume")`，不创建第二个 Job |
| `unknown-interrupted` / `reconcile_out_of_band` | 冻结执行写入。可读、请求中断自有工作和断开自有连接。确认无活跃所有者及外部求解进程且未加 `read-only` 锁后，经 MCP `recover_tx` 或 CLI `omp-fluent recover-tx <run_dir> --tx <tx_id> --resolution <处置> --operator <name>` 对账；急停/中断后仍可对账。核销不是机器补偿、提交或自动重试资格 |
| 失联、`lost_worker_lease`、`external_exit_unverified` | 停止新工作，查 `task.external_holds`。租约过期、心跳消失、`connected=false` 均不证实退出。执行范围内按原 Run 用 `omp-fluent reconcile-execution <run_dir> --attempt <attempt_id>` 核退出；身份不明保留占用。退出不解冻事务、不恢复预算、不取消停止 |
| `job_reconciliation_required`、`resumable` 或 `blocked` | 由原调度路径对账 Job。终态已提交只核对和补交付；旧主与进程退出已证、检查点配对及绑定有效，才按原 Job `resume`。`retry` 仅在平台判定可重试且实机后端空闲时用，保留原指令、Grant、预览和用量。研究成员走[原计划](parametric.md) |

用户叫停不是暂停：按原指令选择 `point`、`study` 或 `task`，例如停止整个任务用 `omp-fluent stop-task <run_dir> --scope task --reason "用户叫停整个任务"`。`stop.state=requested` 只证明已记录；在途调用到安全边界后再核实退出。`solve_control(run_dir=r, action="interrupt")` 只对已有 Job 或自有连接减险，不恢复写权限。停止、撤销或用量未证不得自动重提。

## 已有终解还要增加迭代

先 `case_inspect(run_dir=r, verify_hashes=true)`，核 `final_integrity` 的来源、受控性、终解对与重载回执，以及任务余额。对已完成的受控 v2 稳态 Run，任务明确追加时才用 `omp-fluent continue <run_dir> --extra-iterations <正整数>`。核 `source_run_dir`、`checkpoint_origin`、新 `run_dir`、`required_actions`；这是新项目和 Run，不是原地加步或已经求解。复核末阶段计划、重新准入排队，沿用任务用量，不继承 Grant。

配对重启要求登记同目录同名主干的 Case/Data，核双哈希、内部引用、维度、网格、场覆盖和组分顺序；`source.kind=case_data` 配 `solution.initialization=resume`，不得重新初始化。`external_files` 不能冒充受控父解，`registration_only`、来源矛盾或 `invalid` 不作受控续算依据。v3 不套用 `continue`：只在区域预检允许的 `regional_solve` 配对重启中保持设置，不带 UDF 或转换。时间步研究不是追加稳态迭代。

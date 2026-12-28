# 第十二阶段 · 查询单个工作流 Run 的进度

在运行 `workflow advance` 的工作站上另开终端。用已核对的 `workflow plan` 中对应 Run 的 `snapshot_sha256` 作为 `--request-sha256`。这里固定的是该 Run 的 `input/spec-snapshot.json` 文件哈希。索引哈希、计划哈希、`spec_sha256` 均不能替代。

```powershell
omp-fluent workflow progress "<project>/runs/<run_id>" --root "<workspace>" --request-sha256 "<snapshot_sha256>"
```

位置参数可以是相对于 `--root` 的路径或该目录内的绝对路径。每次命令查询一次，只读指定 Run。重复查询可查看后续批次。首批发布前返回 `awaiting_worker_sample`。作业不在 `running` 状态时返回 `running_worker_required`。

## 如何读结果

- `sample_utc` 和 `sample_age_s` 对应最近发布的批次。心跳 `heartbeat_utc` 单独更新。批次间隔内没有逐迭代读数，心跳更新也无法证明新批次已经完成。
- 稳态 `progress.completed_iterations` 是实际完成的迭代数，`planned_iterations` 是预算上限。联合判据可能提前停止。查询用冻结设置和已发布批次重算残差、流量守恒、观测量稳定性及连续通过次数。`diagnosis.state` 描述最近一批的判据或趋势。
- 瞬态 `completed_steps / planned_steps` 描述物理时间步，`actual_inner_iterations` 单列实际内迭代数。`active_samples`、`missing_samples` 和 `observed_span_s` 描述剔除初始过渡期后的统计窗口。尚无有效采样时跨度为 `null`。同时查看 `unconverged_steps` 和 `window_reason`。两半窗口的均值漂移检查不能证明 RMS 已收敛，也不会触发统计早停。
- `resources.host` 记录查询当时本机的可用内存和 Run 所在卷的可用空间，单位为字节。内存下限沿用 Worker 的 `OMP_FLUENT_MIN_AVAILABLE_RAM_GB` 计算规则，运行查询的终端应与 Worker 使用相同配置。运行期间不扣除启动预估内存和其他作业的预约量。
- `resources.worker_sample` 中 `peak_sampled_rss_bytes` 为截至该批次的 Worker 采样峰值，`min_free_disk_bytes` 为历史采样最低值，`elapsed_s` 为当时累计耗时。三者均可能落后于当前状态。冻结的 `resources.limits` 中 GB 按十进制计算，`max_cores` 是配置上限。

## 稳态暂停与重试

缺测触发暂停时，`paused_missing_sample` 只记录读取失败。恢复后，在同一事务成功补采前，查询返回 `awaiting_worker_sample`。查询核对暂停、恢复和补采记录后，只计入一次实际完成的批次。

显式重试后，查询核对旧段的回滚记录、上一个可恢复检查点、重试和重新领取事件。已回滚批次不计入完成量。新 Worker 首次发布前仍返回 `awaiting_worker_sample`。例如，已提交 10 步、随后 20 步回滚、新 Worker 又完成 10 步时，查询显示完成 20 步。恢复已有批次或执行恢复调参后，联合收敛窗口重新累计。当前事务回滚或恢复证据不一致时，查询会阻断。

## 返回状态与适用范围

退出码 0、`status=ok` 仅表示查询取得一致观测，且所列采样没有触发资源限值。退出码 2、`status=blocked` 时查看 `reason`。资源越限会保留读数并列出 `resources.issues`。读数缺失、租约过期、进程身份不符、快照或事务绑定失败时不补零。遇到 `worker_changed_retry` 或 `inconsistent_transient_history_retry`，可在下次发布后重查。持续不一致时应检查作业台账和历史文件。

[实现](../../src/omp_fluent_mcp/network_progress.py)适用于单阶段、三维 SI、不可压等温 SST 工作流的稳态分段作业和二阶隐式瞬态重启作业。沿用 `solve_monitor` 的判据、诊断和瞬态历史核对逻辑。命令核对冻结快照、作业租约、领取事件、事务及已发布样本，不扫描其他 Run，不连接 Fluent，不申请授权，不刷新投影。查询不会重新散列项目全部原始输入、复核原始求解日志或重放完整研究。输出始终保留 `advisory_only=true` 和 `physical_verdict=UNKNOWN`。正式审查仍按工作流回放和独立复核执行。

[合成测试](../../tests/test_workflow_progress.py)使用临时 RunStore，覆盖只读文件校验、瞬态历史不完整、稳态分段重试、缺测补采、恢复调参、运行期资源下限、并发回滚、租约、路径与快照漂移。

## 运行中对照

2026-12-28 只读检查归档 C 中档独立重算第二档。四核作业发布第 160 批时已完成 640/2,316 步，累计 640 次内迭代，流动时间 0.960 s。暖机后已有 107/526 个样本，跨度 0.636 s，状态为 `insufficient_post_burn_in_samples`。当时系统可用内存 6,481,580,032 字节，工作进程历史采样峰值 2,515,525,632 字节。时间历史截至当批的 SHA-256 为 `fb2cf868eaa40e2ecf263fc7ea0ada1fa23112f1384845e8ea029a891a97a93a`。这是一份过程记录，完整历史会继续增长。

另对[两组三档已完成的稳态任务](phase8-steady-v4.md)复验 453 条已发布样本。按每段的起始批次、剩余步数和事务标识核对后，重放联合判据。C 中档在 530 步满足判据，其余五档均在 800 步达到上限。本项只复用稳态判据函数，不将已结束作业伪装为活动作业。

# 02 · 自主划网、后台求解与进度监控

[← 上一步：立项与冻结](01-plan-and-freeze.md) · [使用指南](README.md) · [下一步：验收、恢复与出图 →](03-verify-recover-and-figures.md)

## 第一步：AI 按任务预览并划网

用户提出实算任务就足够了。AI 不索要启动、建网、求解或计划内恢复的人工授权，也不要求预先打开授权会话。以下是一条完整指令：

```text
请完成【项目目录】下的仿真，按冻结预算自行划网、核验网格并求解。
监控残差、守恒与【关键工程量】，按计划恢复可恢复的停滞；最后复核终解并交付报告。
```

AI 核对输入、规格、主机能力与预算，预览后用相同摘要和幂等键提交网格事务。必要的原生 `mesh-check`、`reopen-check` 会使用 Fluent 许可，须计入实际资源消耗；纯离线检查不启动 Fluent。

### 网格划好了，能开算吗？

已有网格或刚完成划分时，可以先让 AI 按[网格转入求解的条件](../../memory/contracts/mesh-to-solve.md)检查本次网格。

只传 `run_dir` 调用 `mesh_audit`，查看 `handoff.verdict`。新受控网格要求 `volume.cas.h5`、`selected.json`、`quality.json` 与三份原生记录共同提交。分别核对 `native-check.trn` 的拓扑诊断、区域与边界绑定、边界面积，以及 `native-quality.trn` 和 `ranges.json` 的质量证据。无法识别完整检查、出现原生告警、文件漂移时暂停。旧回执缺少任一报告哈希时返回 `UNKNOWN`，需要重新采集原生证据。通过只说明网格证据齐全，不代表已授权求解。

求解后用 `case_inspect(run_dir=..., verify_hashes=true)` 或 `omp-fluent inspect-artifacts <run_dir> --verify-hashes` 查看 `setup_snapshot`。它只展示受控终解重新加载后实际核对的设置和控制量，不以目标规格替代实测。旧记录无观测值、终解缺失或哈希不符时为 `UNKNOWN`。

传入 `h5_path` 或手填指标时只做独立诊断，不与 Run 回执合并。`threshold_verdict` 是手填数值的阈值比较；`missing_metrics` 和 `invalid_metrics` 分别列出缺测和无效的必需指标。直接加载已有文件而没有受控划网回执时，不能据此宣称网格已经放行。

```text
请只读检查【本次计算目录】的网格，先告诉我能否进入求解预览。
查记忆库，说明选用了哪套工况标准。将最小体积、最小正交质量、最大偏斜度和最大纵横比
的实测值、限值、证据来源和判断放在一张表里。核对单位、边界及网格文件是否与本次记录一致。
缺数据就说明需要补测什么，超限就指出最差单元和修复建议。先不要启动求解。
```

## 第二步：AI 自动排队并启动 Worker

任务包含求解、网格满足条件且预算足够时，AI 核对操作预览，只提交一次，并启动对应环境的 Worker。已有作业时先看状态，不重复排队。`queued` 仅表示已入队，`completed` 仅表示求解事务提交，不等于达到物理目标。

| 入口 | 默认行为 |
| --- | --- |
| `check-project`、`mesh-build <run_dir>`、`study preview` | 只检查或预览，不激活执行权限、不启动求解 |
| `mesh-build <run_dir> --prepare-cad` | 仅在明确要求建网、且为 v2 STEP 来源时，先由助手执行。调用 FreeCADCmd，绑定几何检查结果，再做普通预览；此步骤不启动 Fluent，不和提交参数混用 |
| `mesh-build <run_dir> --task-scope mesh --preview-sha256 <摘要> --key <幂等键>` | 仅划网格：核对预览后自动准入 `mesh`、`qualify`，验收后停止 |
| `mesh-check`、`reopen-check`、`doctor --check-license` | 必要的独立实机检查。任务内传 `--run-dir <运行目录>` 计入预算；没有对应 Run 才按 `standalone` 单列回执。不是零许可操作 |
| `omp-fluent solve submit <run_dir>` | 实机后端按冻结规格预检并提交作业；AI 随后启动 `python -m omp_fluent_mcp.worker <run_dir>` 或核对已有 Worker 接管 |
| `omp-fluent study run <control>` | 在冻结计划内按点串行执行，各设计点独立记账 |
| 直接用 MCP 调用写工具 | AI 在机械安全护栏内默认全自主调用，直接通过 `run_status` 核对停机围栏、只读锁、余量与未决事务即可，无需人工授权或预开会话 |

后台 Worker 已接管后可关闭 AI 客户端，保持工作站运行即可。若用户只要求方案、离线检查或网格，AI 不得顺带启动求解。

例如，上一轮只划网格，本轮要求在该网格上继续求解：AI 复核 `mesh_audit.handoff`，直接对同一 Run 使用 `solve submit`。无需手工审批或先 `connect`。停止任务后仍可用 `solve_control(action="interrupt")` 请求停止自有作业，或确认无活进程后经 `recover_tx` 对账未决事务，但不能借此恢复执行或重提。

有监控或瞬态监控、无计划图件时，需要报告，不要求图片。Worker 的 `delivery_error` 记录当次交付缺口，`evidence_error` 单列机械复核问题；两者不能撤销已提交的求解。重开 `completed` 作业会复核现有文件，不会再次求解。用 `assessment.delivery` 查看当前缺口，在原 Run 只补缺少的交付物。报告可以在数值未达标、尚未签核时诚实交付。

`solve submit` 成功只表示 Job 已被接收。`solve run` 要求作业和承诺的交付操作完成；交付或清理错误返回 2，其他未满足的操作返回非零。到达迭代上限后可以成功交付诊断结果，不能因此宣称收敛。`job_reconciliation_required` 说明终态提交和 Job 尚未对齐，不能重提或更换 Grant。

### 同一任务、独立重复与资源上限

任务可以跨多个 Run。只补交付时在原 Run 补齐计划图件并运行 `report_build` / `build-report`，不要重提终解。同一规格重新冻结、改输入文件名、重启 Worker 不会自动变成独立研究。确实独立的重复实验通过 `--independent-source` 绑定新来源，不要自行编造新编号来抵消停止。参见[谱系和预算](../architecture/storage-and-saga.md#一个任务跨多个-run)。

若任务明确给出累计执行总额，可在首次冻结时使用：

```text
omp-fluent init-run --project-dir <project_dir> --run-id <run_id> --decision "本次仿真" --task-execution-seconds 3600
```

另有 `--task-core-seconds`（分配核秒）、`--task-wall-seconds`（活动时间并集）、`--task-recoveries` 和 `--budget-postprocess`（纳入图件渲染）。不指定总额时仍执行原规格和工作站约束。看 `run_status.task.budget` 的 `used`、`reserved`、`remaining`；`null` 可能表示没有该上限或没有可证明的用量，结合 `limits` 和 `state` 判断。不能以重试或续算重置余额。

**暂停和叫停不同。** 暂停用 `solve_control(action="pause")`，在线恢复由原 Worker 执行。永久停止本次任务用 `omp-fluent stop-task <run_dir> --scope task --reason "用户叫停"`；只停一个研究点用该点 Run 和 `--scope point`，只停该研究用 `--scope study`。确认请求已记录后，仍要等在途调用到达安全边界，核对 Worker 和求解进程退出。

研究中断后先按原计划重开。`study run --resume` 只续接已对账检查点，或重试尚无求解事务的受阻 Job；不会重跑已提交终解。队列提示 `complete_delivery` 时只补图件或报告；`reconcile_job`、`reconcile_execution` 或 `review_resource_usage` 分别核对作业、外部进程或计量。`complete_for_plan` 仅指本计划已执行，不表示数值、网格无关性或实验验证通过。

**何时可以再次启动？** 没配置任务总额也必须确认旧执行已退出。`disconnect` 返回 `connected=false` 不足以重连。若 `run_status.task.external_holds` 非空，先核对原 Run、尝试和所有者；按[异常恢复](03-verify-recover-and-figures.md)核实退出。仅补交付不要重提求解。创建中断时沿用原项目、Run 名和原参数重试创建；正式成员丢失、身份冲突时保留现场，不可删台账或换名绕过。

### 从按临时目录加锁的版本升级

1. 先停止旧入口接收新任务，等待原 Worker 正常结束或按原任务范围请求停止。关闭旧 MCP、CLI 调度与自动重启，核实原求解进程树退出。禁止新旧版本同时派发。
2. 保留原目录与台账。在每个旧启动环境用新版执行下面的**只读盘点**，确保原自定义临时目录在该进程的 `TMPDIR`、`TEMP` 或 `TMP` 中可见。另查各原 Run 的 `run_status.task.external_holds`。不能只看预留核数，零核也可能占槽。

   ```text
   python -c "from omp_platform.jobs._reservations import reservations, totals; rows = reservations(); print(len(rows), totals(rows))"
   ```

3. 有占用、锁忙、身份缺失或路径异常时不切换。按[退出核验](03-verify-recover-and-figures.md)对账并复查，不删锁或改预算。若无法列全旧启动环境，先在运维侧确认旧负载全部退出；不能用一次空盘点代替。盘点不会迁移文件，更不会自动发现从未暴露的自定义目录。
4. 全部更新后，在同一账户、同一台工作站使用统一资源配置。各客户端可以使用不同临时目录。不要把账户内的 `.omp-fluent-workstation/` 当作临时缓存清空。

## 第三步：随时用自然语言查进度（不打断求解）

在计算运行期间，你可以随时发下面这句话给 AI：

```text
请帮我检查当前 Run【Run 编号或路径】的最新运行状态，不要打断计算也不要重复提交：
1. 后台进程是否仍在正常推进（请区分“进程有心跳”和“实际迭代步数在前进”）。
2. 目前算到第几步、最近一次保存检查点的位置在哪里、还剩多少预算。
3. 当前残差、质量/能量守恒以及我最关心的工程监控量趋势如何，有没有发散或振荡迹象。
4. 列出还没通过的方程或物理量、当前值、限值、窗口覆盖的实际步数与连续达标批次。说明是还需计算、等待采样，还是已经达到预算上限。
```

具体判据和历史回放方法见[稳态收敛与停止条件](convergence.md)。

---

<details>
<summary>哪些情况不会自动放行？</summary>

- 遇到 `stop-task` 急停围栏、`lock-readonly` 显式只读锁或 `unknown-interrupted` 未决事务冻结时，系统强制阻断写入。确认无活跃所有者与外部求解进程后可通过 MCP `recover_tx` 或 CLI `omp-fluent recover-tx` 对账。
- 输入漂移、快照篡改、网格未达标、预算不足、活跃进程占锁或客观证据不足时如实报告并阻断，绝不绕过机械安全护栏。
- `approve_gate` 与 `omp-fluent gate approve` 签发 `EVIDENCE-COMPLETE` / `PASS` 均严格核验冻结快照、输入完整性、事务完整性、客观证据与 SP0 Profile 漂移，证据不足一律阻断。

</details>

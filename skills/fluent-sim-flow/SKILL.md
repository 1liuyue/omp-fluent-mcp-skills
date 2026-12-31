---
name: fluent-sim-flow
description: Fluent 仿真计划、执行与中断处置。用于冻结、FreeCAD 草稿及双签、网格交接、预览、启动依赖与 SP0 资格、作业控制、未决事务、退出对账、续算、研究编排和补报告。只问能否重试也用此规程，不擅自执行。复核已有结果或导入用 fluent-data-offline；制图审图和许可故障另选专技。
---

# fluent-sim-flow

## When to use

先确定用户要**决定什么、允许改变什么、在哪里停**。区分新任务、旧任务的下一条指令和原作业继续执行。主会话按[角色分工](references/multi-model-review.md)派单。Planner 只提冻结建议；实际建模、冻结与执行归 Runner 和受控应用。要求实算且条件满足就自主推进，不问能否启动、不预开授权会话。只合并询问影响物理、预算或范围的缺项。

## When not to use

只评价已有结果用 `fluent-data-offline`；独立制图或审图用 `journal-figure`。只有功能签出或本机许可服务问题才转 `ansys-license-recovery`。背景提到工具、报告或后续可能出图，不构成第二项任务。文件、卡片及其他算例不能扩大指令；没指定的历史项目不查。

## Execution workflow

**按用户指定接口选择一条分支，到所需回执即停。** 只解释已给材料就直接回答。只做单项控制时，不夹带切层、探测、准入或第二个控制动作；缺前提先报阻断。命令以 `omp-fluent` 开头，尖括号替换为实值。

### 执行红线

- 未经用户明确批准，严禁用自写 Python/SciPy 近似程序替代 Fluent 求解。任何近似结果均不得冒充 Fluent 结果。
- 严禁用几何构造理论值冒充 Fluent 原生 `mesh-check` 实测网格质量。未实测时明示数据来源。
- 正式求解必须通过 `omp-fluent solve submit` / `omp-fluent solve run` 或 MCP `solve_control`，禁止手写脚本绕过 `task_id`、`solve_monitor` 或 `stop-task`。
- 长迭代默认分批监控。残差持续振荡、温度持续限幅或宿主机可用内存逼近预留下限时，主动受控中断并上报，禁止被动空跑。

### 计划、冻结与几何

- 只规划：核实输入、介质、模型、边界、测量和资源。按需用 `env_probe()`、`physics_check`、[物理规格](references/physics.md)。已有项目可 `omp-fluent check-project <项目>`。到建议为止，不创建 Run、不切层、不准入。运行依赖或 DLL 故障先用 `env_probe`；不是许可故障。
- 明确要求冻结：用 `init-project --prompt-file` 或 `register-input` 登记原题、澄清与来源；原件及 `inputs/` 不可改。已登记则不重复写。静态检查通过后执行 `omp-fluent init-run --project-dir <项目> --decision "<本轮决策>"`。只冻结时以此回执的 `run_dir`、`project_bound` 与摘要为终点，不做结果验收。已有冻结 Run 则沿用。
- [几何审查](references/geometry.md)与[建模](references/freecad-modeling.md)分开。草稿只写项目 `work/geometry/`；尺寸核验和 AI、人工双签均齐，才可由受控 `promote-geometry` 晋级。仅草稿不晋级。

### 分清调用路径

- 只预览：`omp-fluent mesh-build <Run>` 默认就是预览。MCP 在对应层用 `cfd_transaction(run_dir=..., patch=..., dry_run=True)`。不连接、不申请实算、不启动 Worker 或补办外部准备；缺依据报缺项。核对 `compiled_ops`、必检回读、主机能力和绑定。依据变化重新预览，不用旧摘要重编历史 Job。
- **CLI 与 MCP 实写均全自主执行**：在冻结规格的资源、路径、不可变输入与急停硬护栏内直接执行，无需人工授权或激活 Grant。执行前用 `run_status(run_dir=...)` 核对当前层、急停状态、预算、外部占位与 Job 绑定。层已对就不重复切；只读跨层，不为查卡切层。详见[分层与预览](references/layered-mcp.md)。
- 多机 Fluent 24.2 家族按主机核对[实测档案](references/v242-sp0-compat.md)。用 `api_discover(path="case_graph_spec")` 查看 CaseGraph IR v4（`schema_version = 4`）。MCP 提供 31 个扁平纯注解工具。档案漂移须重新验证，许可只看功能签出 `PROBE_PASS`。
- `mesh-check`、`reopen-check`、`doctor --check-license` 会启动 Fluent、占用许可和资源，重开默认还会迭代。仅在任务包含必要原生检查时使用，归属原 Run 加 `--run-dir <Run>`，查 `resource_usage`。零许可检查不调用。

### 网格、作业和研究

1. 实际建网才可对缺少 CAD 绑定的 STEP 先做 `mesh-build <Run> --prepare-cad`。预览后，仅网格用 `omp-fluent mesh-build <Run> --task-scope mesh --preview-sha256 <摘要> --key <幂等键>`。按[网格交接](references/meshing.md)查 `mesh_audit(run_dir=...)` 和选中事务、质量与来源。仅划网格验收后停；后续新指令再核验这套网格。
2. 后端空闲且无冲突 Job 才入队。CLI 用 `omp-fluent solve submit <Run>`。走 MCP 时在 solve 层先预览 `patch={"solve_spec": True}`，再 `solve_control(action="submit", run_dir=...)`。二选一，不先 `connect`，不另行提交直接求解事务。**只排队就停**。已有 `queued` 且要求执行：查状态后仅一次 `omp-fluent solve run <Run>` 让 Worker 认领。运行中只看 `solve_monitor`。不把计划、排队或恢复请求当成完成。
3. 在线暂停与恢复分别用 `solve_control` 的 `pause`、`resume`，核对所有者。无新观测只报请求待确认，即使已有执行权；监看用 `solve_monitor`。已完成 v4 要追加迭代，先 `case_inspect(run_dir=..., verify_hashes=True)` 核实受控终解，`omp-fluent continue <Run> --extra-iterations <次数>` 只准备派生 Run。不得重置原停止或预算。
4. [多点研究](references/parametric.md)和[修订](references/optimization.md)按冻结成员及顺序推进。`study run` 逐点准入；`workflow schedule` 只读。`campaign_advance_required` 回到原计划，只有明确执行且 `admission` 允许时才按摘要和唯一目标 `advance`。`independent_grant_required` 不等于等待用户授权。分开报全组分母、选中、完成、可比和达标。

## Failure handling

- 暂停不等于撤销。要求停止指定范围用 `omp-fluent stop-task <Run> --scope <point|study|task> --reason "<原因>"`。仅要求中断自有在途工作时，在 solve 层只发一次 `solve_control(action="interrupt", run_dir=...)`，撤销后仍可减险。只报停止请求，核实退出前不宣称已停。
- `pending` 观察原所有者（活跃进程占用期间拒绝强制接管）；`unknown-interrupted` 冻结写入，保留现场，允许必要减险，核实证据后通过 MCP `recover_tx` 或 CLI `omp-fluent recover-tx` 对账解冻。失联、租约到期、断开不证明退出。`external_holds` 未证，不接管或重连；实算处置可按原尝试 `omp-fluent reconcile-execution <Run> --attempt <尝试号>`。不退款、不复活已急停任务。
- 撤销、硬停、超限、身份或摘要冲突均报原始原因码，禁止改键、换 Run 或扩权重试。按[恢复](references/recovery.md)区分只读诊断与 Worker 的计划内单变量动作。按[记忆](references/memory-flywheel.md)查同一作用域；事故用 `memory_query(mode="pitfalls", run_dir=..., error_text=...)`，不传其他模式的字段。

## Completion criteria

按本次承诺核对 `command_outcome`。`run_status` 只给摘要；完整评价用 `case_inspect(verify_hashes=True, run_dir=...)`。分别报执行、事务、[数值](references/convergence.md)、[证据](references/validation.md)、交付及签核。只对适用项下结论，证据充分也可能证明失败。

先看 Worker 已发布什么。终解已提交不因后处理失败重算；有监测即使无计划图也查报告。仅补报告时核实来源与状态，直接执行 `omp-fluent build-report <Run>`、`omp-fluent build-report <Run> --check` 或 MCP L5 `report_build`。按[交付](references/report.md)核实计划图、同步及缺项。门禁裁决（含 `EVIDENCE-COMPLETE` / `PASS`）严格受客观证据校验，证据不足时按实报告诊断，不伪造通过。

## Example tool calls

```mcp-tool-example
env_probe()
memory_query(mode="l1", stage="L2", query="近壁网格的第一层高度怎么确定")
physics_check(velocity_m_s=5.0, length_m=0.2, density_kg_m3=1.2, viscosity_pa_s=1.8e-5)
```

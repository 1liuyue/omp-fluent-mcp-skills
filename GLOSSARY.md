# GLOSSARY — OMP Fluent 领域统一术语表

本表冻结项目核心术语，确保代码、文档、Skill、MCP 工具与审查记录口径一致。

- **RunStore (`state.db`)**：位于 `.evidence/state.db` 的 SQLite 本地事务台账，是单次运行元数据、单调事件 `seq`、授权、门禁、事务状态与产物索引的**唯一写入真源**。
- **Read-Only Projection**：由 `RunStore` 确定性导出的只读文件（`run.json`、`manifest.json`、`README.md`、`.evidence/events.jsonl`、`runs/INDEX.md`），严禁业务代码反向修改。
- **Artifact（产物）**：某次运行生成或接收的具体内容。存在、登记、内容完整、来源可证、已正式提交、适合某项用途分别判断。
- **Publication（发布）**：把同一批经核验的产物、来源与依赖共同确认为一版。候选文件或部分成员不是已发布版本；修订改变当前版本，不重写历史事实。
- **受控终解**：同一求解终态提交绑定的 Case、Data 和真实回读证据。分段检查点、配置快照、外部导入或人工对账不能替代；终解提交也不等于数值通过。
- **Checkpoint（检查点）**：具备恢复依据的同源状态组。可恢复性取决于身份、依赖与实际完整性，不按文件时间推断。经核验不再被依赖且完成清理的副本，与必要证据丢失不同。
- **Saga Compensating Transaction**：面向外部 Fluent gRPC 进程的补偿事务（`pending → checkpoint → apply → readback → verify → committed`）。不声称跨进程 ACID；若崩溃或回滚未证实，必须落入 `unknown-interrupted` 并冻结所有写工具，待确认无活跃进程后经 MCP `recover_tx` 或 CLI `omp-fluent recover-tx` 对账。
- **Mechanical Verdict**：校验器与门禁使用的裁决枚举，严格限定自 `omp_platform.verdicts`（`PASS` / `EVIDENCE-COMPLETE` / `FAIL` / `FAIL-ACCEPTED` / `UNKNOWN` / `N/A` / `BLOCKED`）。离线数据审计与报告生成上限为 `EVIDENCE-COMPLETE`，最终 `PASS` 须通过客观门禁校验签发。
- **Assessment（当前评价）**：按 `scope`、`purpose` 和 `verification_depth` 从冻结规格、台账和证据推导的视图。`assessment_version` 独立于 SQLite Schema；评价不授予权限，也不是新裁决枚举。
- **Command Outcome（命令承诺）**：`command_outcome.met` 只回答这次操作是否兑现。例如生成诊断报告成功，不等于图件交付或数值验收通过。
- **Execution / Transaction Integrity**：分别回答指定工作是否完成、是否有匹配且可靠的提交。`Job` 完成、事务提交、终解字节仍可信是三个问题。
- **Numerical Acceptance / Evidence Completeness**：前者回答冻结数值要求是否达标；后者说明能否证明指定主张。可信的原始记录可以充分证明未达标。单网格质量不能证明网格无关性。
- **Delivery**：按要求逐一核对报告、计划图件、来源、实际内容和登记摘要；不以 Worker 的退出码作为交付证明。
- **Physical PASS**：符合当前冻结快照、输入完整性、事务完整性、客观证据与 SP0 Profile 校验后，通过 `approve_gate` 或 `omp-fluent gate approve` 签发的通过裁决。记录、资格与当前有效性分别查看；历史 `PASS` 字样不足以证明当前有效。
- **Task（用户任务）**：共享目标、整体停止约束和明确总预算的一组执行。可包含多个 Run、阶段和研究点；相同物理参数既不证明同一任务，也不证明一次独立复现。
- **Lineage（任务谱系）**：原始任务与重冻、检查点续算、重划网格及研究点派生之间可回溯的归属。它关联成本和停止围栏。
- **任务成员**：由根账和子 Run 出生记录共同绑定的派生执行。预登记只保留创建意图；目录已经存在或出现 `state.db` 都不等于正式发布。
- **Study（研究）**：冻结设计、成员顺序及评价条件。**Design Point（设计点）**是其中一个明确位置及其输入；它的 Run 被选中、已提交、可比较，是三项不同事实。
- **Task Scope (`task_scope`)**：本次任务的操作边界和停止点。冻结规格给出技术需求，不替用户决定本次要执行到哪一步。仅网格任务即使规格含求解和图件，也只需 `mesh`、`qualify`。
- **Execution Scope / Read-Only Lock**：默认在机械安全护栏内以 `autonomous` 模式全自主执行，无需人工激活 `Permission Grant`。可通过 `omp-fluent lock-readonly` 施加显式 `read-only` 锁定，或通过 `omp-fluent stop-task` 触发急停围栏。
- **CaseSpecIR / 执行计划**：前者是规范化的物理意图、单位及约束；后者按顺序列出本次操作、测量与必检回读。两者不授予执行权，序列化副本不是可原位修改的指令。
- **运行绑定 / 预览摘要**：将实际输入、区域、参考面积、主机资格与会话参数绑定到执行计划。摘要用于核对预览与执行是否一致；它不证明当前授权、预算、租约或物理结论。
- **Solve Job**：绑定 `job_id`、`grant_id` 和 `preview_sha256` 的求解作业。`queued` 表示已排队；`completed` 表示求解事务已提交，不表示数值合格、交付完整或已签核。
- **Worker / Lease**：Worker 是一次认领的执行者，不是 Fluent 进程。租约是与作业、指令、代次和进程身份绑定的限时写入资格。失联不证明进程退出；心跳不证明数值推进。
- **外部退出证明**：对本次启动观察到的本机进程身份及其退出的核验。断开 Python 会话、SDK 应答、Worker 退出、文件锁释放都不是该证明；证明也不意味着已结算资源或已核销事务。
- **任务预算 / 尝试**：同一任务的显式资源上限由根 Run 记账。预留不是实耗；以尝试标识去重，累计执行秒与活动墙钟秒分别计算。未取证不等于零。
- **上界扣账（`bounded`）**：外部进程已证退出、准确耗时仍未知时，依据原尝试的同机同启动周期单调计时区间保守扣减预算。`budget_debit` 用于限额，`used` 不补测；既不是退款，也不代表授予执行权。
- **Workflow Layer (`L0–L5`)**：按仿真流程划分的 6 层接口面（`L0 env`、`L1 frame`、`L2 mesh`、`L3 solve`、`L4 post`、`L5 deliver`），按 `(session_id, run_id)` 隔离；只读 `[R]` 跨层自由，写/删 `[W]/[A]/[D]` 严格按层门禁。
- **TopologyManifest**：31 个 MCP 工具中，`case_discover` 返回此离线清单，`spec_compose` 据此生成 CaseGraph v4 草稿并列出待确认项。`udf_audit` 只提供源码哈希，审计裁决保持 UNKNOWN。
- **Skill / Agent**：Skill 是操作规程，Agent 根据当前任务做判断。Planner 只建议，Runner 或受控应用冻结和执行，Reviewer 独立只读。三者都不能绕过 Python 机械安全护栏或客观证据门禁。
- **Canonical Memory Source**：仓库根 `memory/` 的 `omp-public/*` 正文是公共规范源。发行包携带 `_bundled_memory/` 副本，不含私有层和候选目录。L0 目录、L1 摘要、L2 正文是检索深度，不是执行层。
- **Runtime Memory Overlay**：`user/*` 和明确项目的 `project/<slug>/*` 分层生效。显式 `overrides` 指定上游，版化覆盖还要匹配当前生效的 `base_version` 并说明 `rationale`。未版化旧卡之间保留显式覆盖。`revision` 绑定实际正文和元数据；召回、采纳声明和操作回读分别取证。
- **Pitfall Replay Flywheel**：L5 可将经核实的回滚后调整、或监测调整与试算窗口链写入原项目 `memory/candidates/`。候选隔离去重，不参与检索或自动发布。晋级自动候选须具名复核并从原 Run 复验，不接受模拟回执。设置回读不是收敛证据。
- **BatchSubprocessRunner**：以短生命周期子进程隔离外部工作。退出码不是事务结论；超时只能清理可证明属于本次执行的进程树。
- **Gate Suite A / Gate Suite B**：双套解耦验收门禁——Suite A 为零 Fluent 开源发布门禁（CI 必跑），Suite B 为本机实机资格验证门禁（按许可与外部适配器执行）。

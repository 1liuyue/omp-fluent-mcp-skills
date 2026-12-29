# 存储、投影与 Saga 补偿事务契约（v4.3）

## 1. 本地写入真源（SQLite `RunStore`）

- 路径：`<run-dir>/.evidence/state.db`。
- 本地 NTFS/ext4 启用 `journal_mode=WAL`、`synchronous=FULL`、`busy_timeout=5000`、`BEGIN IMMEDIATE`，每次操作后及时关闭连接句柄；归档前执行 `PRAGMA wal_checkpoint(TRUNCATE)`。
- 若检测到 OneDrive/Dropbox 等同步盘目录，发出告警并允许降级为 `journal_mode=DELETE`；UNC 路径一律拒绝。
- 内置 `PRAGMA user_version` 迁移表与 `projection_dirty` 标志。

### 项目运行与独立运行

`omp-fluent init-run --project-dir <project_dir> --run-id <run_id> --decision ...`、位置参数 `<project_dir>/runs/<run_id>` 和 MCP `create_run` 的同一路径均使用项目初始化。先登记输入、确认 `project.json`，再创建空的运行目录。项目运行校验输入清单、冻结规格并同时锚定源文件和快照摘要。更改输入、清单或项目规格后应新建 Run，不在原 Run 重新冻结。旧运行与独立目录仍可离线查看；未具备项目绑定的运行不能用于 MCP 实机写入。

### 一个任务跨多个 Run

- 初次冻结 v2/v3 时，平台生成任务标识。成员的 `task_lineage` 在自己的 `run_kv`，摘要锚定在 `init_run`。子成员核对父身份摘要和根 Run 的成员登记。研究点从控制 Run 派生，借用终解的物理父点另验。续算、重划网格与 Workflow 重启关联原 Run，不继承 Grant。`physical_sha256` 描述物理问题，输入绑定和快照摘要约束源与规格，预览摘要约束计划，都不是用户指令。
- 无显式父关系的重冻在本项目按物理问题和源文件内容摘要寻找兼容谱系，不因改名或换 Worker 重置停止及用量。冲突、父账不可读、来源歧义不得当作新任务。历史无谱系时保留原证据，按旧身份保守核对；缺少可归属用量记 `legacy_unattributed` 或 `unproven`，不补造指令和消耗。
- 独立重复研究可通过 `init-run --project-dir ... --run-id ... --independent-source <file>` 提供包含非空 `nonce` 的来源文件，仅保存与绝对项目路径、规格摘要和 Run ID 绑定的来源指纹，避免误混入既有任务谱系。
- 身份、停止围栏（`stop-task`）、显式只读锁定（`lock-readonly`）和预算事件用 `phase=execution`，不混入 `phase=solve` 的 Job 计时流。提交、认领、连接、事务开始与发布、分段边界均复核当前停机、只读锁、冻结快照与预算约束。

### 一致性与任务预算

同机 CLI、MCP、Worker 和独立检查必须使用同一 OS 账户、受保护的本机账户目录和一致的工作站配置。执行锁、槽位锁及占用索引共用该账户的 `.omp-fluent-workstation/`，不由调用方的 `TEMP`、`HOME` 或项目配置选址。B6 项目点锁只排序同一目标的派发，不能替代此锁。先取 `omp-fluent-execution.lock`，再进入相应 SQLite 写事务，排序成员登记、准入、认领、停止、工作站容量与任务预留。根 Run 先写 `task_stop` 再撤销成员 Grant；后者失败也不能放行新工作。未完成出生绑定的单独根登记不授予权限。锁超时和归属冲突均阻断。**不是跨库 ACID 或分布式锁**，不能为未显式关联的异项目副本、不同账户或跨主机调用提供全局去重。

预留成功不是启动许可。登记 `starting` 前在同一短锁内再次检查适用的所有权、区间、停止、冻结绑定、未决状态和余额；先于该决定的停止阻止新启动，后到的停止只在下一安全边界生效。不持决策锁等待外部 RPC。容量按现存声明与本次配置取严，旧无槽数声明的占用按独占处理。只读盘点不写迁移索引；实际取槽时留存已观察到的旧占用，删除旧文件不证明进程已退出。旧版自定义目录无法自动穷举，[升级前必须停旧、盘点并核实退出](../usage/02-approval-and-solve.md)。

**成员发布。** 新谱系版本 2（不是 SQLite 版本）：根账 `task_pending:<member_id>` 是不可执行的创建意图；`task_members_sha256` 同时覆盖意图和正式索引。私有目录完成出生事务，写入冻结锚点和本次 `birth_id`。目录就位后复查父链、路径与出生摘要，在根库同一事务内把意图转成 `task_member:<member_id>`。跨目录暂存必须等最终目录发布。根登记或私有出生中断不影响健康父任务；重试匹配的创建请求可复用逻辑成员号，旧暂存副本不能替代新出生。已落到正式路径但未发布的出生只能以原请求核对后补登记，查询和预演不补写。已发布成员缺失、替换、摘要或父链不符时阻断准入及用量判断；原根仍可记录停止。

**旧账。** 版本 1 只有正式成员，继续核对原出生锚点，不把缺失的旧登记猜成未创建。无谱系的历史 Run 保留项目内兼容判断和未知用量。它的新启动用本 Run 的受保护记录 `task_external_legacy`，不补造历史指令。没有额外任务数据库，不改写旧冻结或回执。

| 口径 | 归属和限制 |
|---|---|
| 单次运行 | `resource_limits` 保留阶段、核数、内存、磁盘与墙时约束，不据此推算任务总额。`OMP_FLUENT_MAX_SLOTS` 只控制并发位置；另核对在用核数、内存预留、可用容量和当前磁盘，不累加可用磁盘或 RSS。 |
| 总额 | 根任务可显式限制累计执行秒、分配核秒、活动墙钟秒、恢复次数。研究总核秒和点预算各自收紧，不抬高根限额。恢复仍受计划和本地硬停约束。 |
| 计量 | 外层尝试耗时相加，活动墙钟取已结算时间段并集，分配核秒是请求核数乘执行秒，不是 CPU 时间。RSS 取可得样本最大值，不是整机同期峰值。建网内部检查、求解内部重载、分段计时与补偿均不重复收费。独立检查单计，可选择纳入外部渲染。 |
| 预留和结算 | 根账 `resource` 事件带尝试身份和摘要链，`task_usage_head` 锚定末项。同一尝试只取最终事实；在途保守预留，启动时复核。原进程消失且未启动的预留可释放；启动后未结算或退出未证不能当作退款。失败、回滚和重试的耗时保留。缺失值为 `null`，无法证明有限余额时阻断。单次 RPC 仍可能超时，按实结算，不承诺瞬间抢占。 |

**外部执行与计费分开。** 在启动前用短锁复核当前资格、停止和冲突，在槽位登记启动索引、在根账同一尝试中记启动事实，再发请求。每次实际启动另有 `launch_id`，退出请求、SDK 应答和已观测进程树退出是不同事实。会话建立和关闭时记录本机 SDK 报告的 host、cortex 及可见后代的 PID 和创建时间；不按进程名猜测。启动半失败、身份不明或仍存活都保留阻断，不以有无总额作条件。不同研究点不借用对方的执行权，仍受共享上限和工作站容量约束。

Python 退出释放文件锁，不等于释放容量。槽位元数据为同机协调索引，已绑定的尝试回查 Run 台账；未证实负载仍占槽位、预留核数和内存。独立检查无 Run，索引保留本机启动观察，不记为任务求解证据。失联后 `reconcile-execution` 只核实指定尝试的退出：原所有者仍有在途权利时不抢占；确认已登记进程均不存在，或确认同机已跨可信启动周期，才解除相应外部冲突。仅进程号复用、不可读、无可核实身份均不放行。进程退出不会撤销 `task_stop`、解冻 Saga、重开 Grant 或补算未知耗时。既有用量缺证本身不是进程活动证据；旧明确失联且无退出依据的记录不能自动洗白。

同次启动按 `(PID, 创建时间)` 保留历次观察的并集，顺序不重要。迟到快照少报已退出的后代不删除旧身份，也不能遗漏仍活着的进程。重复 PID、创建时间冲突或未实际退出的成功声明不能替换既有见证。首次看到树时已有进程消失，只能按可核实范围判断容量，不能据此补造全部进程的存活见证。

**退出后的保守扣账。** `settle-usage` 是带外计量操作，既不发起退出核验也不授权求解。适用前提是已发布的原成员、冻结锚点、完整根账链和匹配的尝试，启动前已持久化时钟，完整观察到的 PID 与创建时间已在存活时绑定，`reconcile-execution` 确认 `observed_tree_gone` 后记录同域结束见证。扣账前重新核对树、原执行者、时钟与未决事务。Windows 用系统 QPC，Linux 用同一时间命名空间的 `CLOCK_BOOTTIME`，均计入休眠；UTC 只能拒绝矛盾，不能推算时长。缺少任一端、跨启动、时钟冲突、启动身份不完整或未决事务均不得新扣账。

带外命令只追加带 `bound_version=1` 的根账 `resource` 事件和更新同事务摘要头，引用原 `uncertain` 摘要；旧读取器仍见 `uncertain`，跨进程重复操作只回读。按时钟精度扩展两端再向外取整秒，迟到的退出核验也全额计入，不按预留或余额截短。累计执行秒相加，核秒乘原请求核数，活动墙钟按同域区间并集，不可比较的旧计量保守相加。作用于任务及适用的研究和点限额。独立原生检查按尝试在阶段预算中只计一次，原检查回执不变。`bounded_attempts` 仍在 `uncertain_attempts` 中；`used` 不作为实测发布，`budget_debit` 和 `remaining` 是保守扣账及可用余额。另有未覆盖缺口则有限余额仍不可用。新事实不能使旧无见证尝试合格，也不改变停止、授权、作业或事务裁决。

## 2. 只读投影

- `run.json`、`manifest.json`、`README.md` 和 `.evidence/events.jsonl` 来自同一 SQLite 读快照。`get_run_meta()` 默认只读。导出先在本 Run 内暂存，再用同一连接的 `PRAGMA data_version` 和短 `BEGIN IMMEDIATE` 复核；未变化才能逐个替换并清除 `projection_dirty`。版本变化时放弃旧导出，不能用 UTC 或最大事件号推断新旧。
- 文件替换不是整组原子操作。`audit-run` 比对数据库重算的内容、事件链、缺失文件和待处理标记。`runs/INDEX.md` 只索引已发布成员，另做项目级协调和重验，不假设所有 Run 共用一次提交。显式 `rebuild-projections` 可重建这五项，不能登记产物、生成业务事件或修复损坏的源证据。

### 产物身份、提交与补偿

写入者先取得 Run 出生、任务成员、冻结规格、执行区间及适用的 Job/Worker 代次。受控事务另核对 `task_tx:<tx_id>`。按 Run 串行发布，不在持有 SQLite 写锁时运行求解器、渲染或读取大型场文件。文件用流式 SHA-256 确认内容，文件身份和变化标记只用于发现核验期间的替换。

| 产物 | 成为正式证据的时点 | 失败后的处理 |
|---|---|---|
| 新终解 | 只从本事务私有目录读取含 Run、事务和快照身份的回读；Case、Data、回读三件套与终态事务共同提交 | 不能回退到正式路径寻找旧文件。终态已提交只复核和补交付，不重算 |
| 选中网格、手工快照、已配置 Case | 事务专属路径及组成员在同一提交内登记；只有已选网格通过绑定复验才能交接 | 失败目录仅供诊断；手工快照或设置核对不证明数值求解 |
| 外部导入 | 独立 Run 同时登记必需 Case、所给 Data/Transcript 与来源事件 | 相同内容可重放；不同内容另用独立 Run。不能继承受控求解历史 |
| 图件、Study 输出、报告 | 验证来源、依赖和上版身份后按组提交；报告与图件各自有发布边界 | 失败不签发新版本。先核验前版和当前依据，不能沿用过期结论 |

需要移动的文件先记录 `artifact_pending`，备份可修订的旧内容，再逐件安装。一个 SQLite 写事务登记索引、适用的 Saga 终态、`artifact_group:*` 和 `publication/publish` 事件并清除意图。当前组与发布事件、出生及适用的执行绑定必须相符；后续 Grant 轮换不改写已发布来源。同一组同内容的重放或补回缺失字节不重复签发。旧修订保留身份和摘要，不承诺永久保存各版文件副本。

若提交应答丢失，先读持久事实。未提交的安装只能按意图撤回、恢复前版，不从孤立文件推断成功。显式 `recover-publication` 或后续合法发布可执行这一文件补偿；身份冲突、备份损坏或台账不可读时保留现场阻断。它不能证明外部退出、签发 Grant、解除停止或核销未决 Saga。未安装的候选与普通诊断文件不作为正式证据。

**检查点退役**：默认预览。按已提交分段、Job、执行代次、冻结依据、元数据和 Case/Data 校验，保留最近可恢复组、设置、恢复最佳点、测量窗口、登记或派生引用。未决、在用、退出未证、成员不明或依赖变化时拒绝误删。删除前复核并持久登记退役意图；中断后只继续处理仍匹配的剩余文件。完成记录和分段回执保留；这不同于无退役依据的缺失。

### 当前评价、报告与历史决定

`assessment_version=1` 是响应契约，不是持久化状态。一次 Run 评价在 SQLite 只读事务内取得 Job、事务、Gate、Artifact、冻结锚点、恢复、交付尝试与签核记录。释放连接后才做大文件重验。读取不创建 Run、不修复投影、不主动对账。`summary` 表示登记事实和未核验项；`full` 重放适用证据。关键记录或观察文件在复核期间变化，返回 `basis_changed`，不得发布为当前通过。文件时间戳只用于检测竞争，不能代替内容摘要；这不是跨 SQLite 和文件系统的原子事务。

- `execution` 以 Job 和终态事务的身份、预览及终态引用为准；没有 Job 时按受控直接事务解释。Worker 在提交后尚未登记完成即退出，须先核对租约与事务，评价本身不认领、不重算。
- `transaction_integrity` 沿用 `transaction_outcome`。补偿回滚、人工标记中止、人工确认和提交不是同一事实。历史 `committed` 不保证当前终解文件完整。
- `numerical` 与 `evidence` 按主张分别判断。每项检查说明适用性、证据、要求、原因码。缺失与相互矛盾分开记录；可核实的反例不会被其他缺证项抵消。旧 `UNKNOWN`、策略版本、停止原因与历史能量单位显示不改写。
- `basis.numerical` 绑定实际求解依据；`report_content` 增加计划图件依据；`delivery` 再绑定报告；`signoff` 绑定评价范围及适用证据。v3 求解报告的产物清单、Gate、Memory 是签发时快照；登记报告本身、重建投影、追加无关记忆或诊断不构成新求解。图件变化影响引用它的报告和交付，报告变动影响交付和适用签核，不否认历史求解。旧 v2 和更早的回执沿用原摘要与显示策略，不批量迁移。
- Worker 先确认求解完成，再生成所需图件与报告，最后复核并推进机械 Gate。`phase=deliver` 的 `delivery_attempt` 只记录尝试，既不混入 `phase=solve` 计时，也不代替当前交付核验。监控和瞬态监控任务没有 `figures` 时仍需报告。
- 默认 Gate 仍是 `environment`、`inputs`、`solve_integrity`、`delivery`。环境和输入检查执行绑定及冻结输入，求解完整性按适用的网格、终解、守恒与监控证据判断；交付单独看必需成果。`mesh_quality` 是检查项，不是新 Gate。`gates` 表保留历史，`assessment.gates` 才是当次机械复核。机械更新不覆盖具名决定。
- `study run` 按选中点的执行和交付承诺返回；`study report` 可以成功返回不合格点。比较资格、网格目标和选择状态独立于 `completed`。`workflow` 的 `reviewed` / `verified` 只说明指定复核操作完成；显式要求的数值或实验条件另判。评价附在响应，不能写入已固定摘要的回放包。

## 3. 外部 Fluent 补偿事务（Saga）

Fluent gRPC 位于 SQLite 事务边界之外，**不存在跨进程 ACID**。写入管线固定为：

`dry_run → preview_sha256 → Permission Grant 校验 → state.db 写 pending → checkpoint → apply → readback → verify → state.db 提交 committed`

**编译和执行边界**。v2 顺序操作与 v3 区域操作都经 `compile_transaction_plan` 生成。运行绑定先解析实际输入（包括正式选网、研究点暖启动和区域映射），再绑定主机、资格、核数与适用的网格尺寸依据。阻断的预检没有可执行操作。`tx.qualification` 按操作而不是按整个 Profile 判断；受控试算不是实测，未实测的单变量恢复不能借用试算权限。

**预览与执行**。`context.preview_version=2` 绑定冻结摘要、归一化请求、实际操作顺序、必检回读、面积与适用的运行依据；心跳和采样时刻不入摘要。提交、Worker 启动和事务提交重新确认绑定。每次变更前复核执行权；进度、暂停、恢复预算、补偿和正式发布由平台负责。适配器实施 SDK 调用并交回实际观察；设置目标不是读取结果。SQL 提交应答丢失先按原事务查询，不凭连接异常重算。

预览和提交均需传入相同的 `patch` 和相同的边界面积依据；预览不再写入面积缓存。只接受支持的设置，`iterations` 为正整数，`velocity_m_s` 或 `mass_flow_kg_s` 需提供明确 `boundary`。`expected_readback` 可追加断言，不能替换必检值。旧预览在升级后须重新生成。 已提交的历史请求仍按原记录回放，不用新编译覆盖旧证据。

`mesh_audit` 与 `recovery_diagnose` 只读。以下独占 Patch 均按正常事务预览、授权、提交，不能与其他修改合并：

- `mesh` 层 `{"build_mesh":true}`，由冻结的 v2 `mesh` 决定路线和物理角色，禁止另传面积。独立会话，需 `mesh`、`qualify`；只有质量、回读及文件摘要通过才可用 `solve_spec` 冷启动。

- `mesh` 层 `{"register_boundary_areas":true}`，另传 `boundary_areas`（m²）。写入与事务回执一起提交；切换求解器也需 `mesh` 授权。
- `solve` 层可单独预览 `{"initialize":"hybrid"}`、`{"initialize":"standard"}` 或 `{"save_reload":true}`。初始化须符合冻结规格，续算禁止重新初始化。`solve_control` 的 `initialize`、`hybrid_initialize`、`standard_initialize` 和 `save_reload` 只返回预览。将返回的 `patch`、`preview_sha256` 连同同一 `run_dir` 和新的 `idempotency_key` 提交给 `cfd_transaction` 才执行。重试同一操作复用原键。
- 手工快照存入 `solve/snapshots/<tx_id>/`。重载与回读核验通过后，Case、Data 和回执随事务一次登记，保留 `solve/final/` 下的正式终解。手工操作本身不能证明求解完成。
- 正式终解的 Case、Data 与 `reload-receipt.json` 固定在 `solve/final/`。三项索引与终态 `solve_spec` 在同一 SQLite 事务提交，`producer=cfd_transaction`，新回读另存 `final_artifacts` 摘要。文件写入不是数据库提交；投影失败保留 `projection_dirty`，不反向回滚已提交的求解。旧回执仍需匹配路径、角色、来源和文件对摘要。
- `ingest-run` 用独立目录，不能重用受控 Run、冒用 `cfd_transaction` 或覆盖同名终解。外部文件可以做离线检查，不补造执行历史。受控续算先复核父终解；没有事务历史的文件对只标为 `external_files`。
- 实机 `connect` 在启动前校验 v2 和 v3 的冻结规格、所需 Grant、事务冻结状态和资源预算。离线预览无需启动 Fluent。
- `solve` 层 `{"recovery":{"symptom":"oscillation","current_residual":0.01,"proposed_changes":{"urf_momentum":0.5}}}`。执行前重新读预算并实际建立检查点；重放同一已提交幂等键不重复扣次。
- `solve` 层 `{"load_source":true}`。`api_discover(path="simulation_spec")` 导出 v2 项目格式。先登记非空 `.msh.h5` 或 `.cas.h5`，把登记的 `rel_path`、`sha256` 和维度、坐标单位填入 `source`。目前仅载入米制坐标，二维需声明平面厚度，裸 Case 不等于已求解，不接受调用者指定的外部路径。`connect` 使用冻结维度、`mode="solver"`、不超过 `resources.max_cores` 的 `cores`，工作目录固定在 Run 内。

`api_discover()` 搜索工具目录；`api_discover(capabilities=true, dimension=2)` 查主机能力。`declared_offline` 不等于可实算。SP0 实测方在 Profile 目录保存独立 `operation-evidence.json`，顶层为 `profile_sha256`（锁文件字节摘要）、`build_id`、`pyfluent_version`、`operations`。每个实测项记录 `operation`、`mode`、`dimension`、`tested_utc`、`run_id` 和布尔 `live_solve`、`readback_verified`。该文件由主机维护，不由 MCP 生成；换 Profile、客户端或工具面后重新验证，旧回执不放行。许可另以 `PROBE_PASS` 判定。
`source.kind="case_data"` 要求同目录同名 `.cas.h5`、`.dat.h5`（均已登记），`data_rel_path`、`data_sha256` 和 `solution.initialization="resume"`。加载前校验内部 Case 引用、版本、维度、网格和每个必需场的分片区间、有限性与物种顺序。另支持米制 Fluent `.msh`。

`solve` 层 `{"solve_spec":true}` 从冻结源开始，依次按 `solution` 初始化或续算、执行各阶段、保存重载并提取通量。`iterations` 为各阶段上限，不是收敛判据。求解准入对新旧 Grant 都按实际网格、编译操作和当前主机能力复核。允许试算的未实测操作需 `solve` + `qualify`；缺动作报 `qualification_required:qualify`，不可用操作报 `operation_unavailable`。试算不等于资格认证，资格认证不代替人工物理签核。

**全自主执行与护栏**：AI 在机械安全底线内默认以 `autonomous` 模式直接执行 `mesh`、`solve`、`qualify`、`recover`、`udf`、`deliver` 等任务范围动作，无需人工授权或预激活 Grant。显式只读锁定通过 `omp-fluent lock-readonly <run_dir> --reason ...` 施加，急停通过 `omp-fluent stop-task <run_dir> --scope point|study|task --reason ...` 触发。

**交接与停止**：仅网格完成后，下一条求解任务先复核同 Run 的网格事务、质量、文件和哈希，再直接 `solve submit` 或提交求解事务。Job 自排队起绑定预览与冻结规格；运行、暂停、可续接或待处置时不允许替换。只读查询不修改状态；`lock-readonly` 可阻止全部后续写入。

`stop-task <run_dir> --scope point|study|task --reason ...` 记录对应研究点、研究或任务的停止要求。范围外的同级点不受局部停止影响。停止后保留对自有作业的 `interrupt` 以及无活进程时的 `recover_tx` 账本对账；不得借此恢复执行、重提、换 Run 或接管租约。已提交的终解即便没有 Job，也只能复用或补交付，不在原 Run 再算。

**独立检查**：`mesh-check`、`reopen-check`、`doctor --check-license` 会使用许可，先获取工作站槽位。传 `--run-dir` 复核冻结输入和预算，实际调用（含失败）写 `native_check` 事件；无 Run 时回执标 `standalone`。`resource_usage` 给出墙时、请求核数、按请求核数折算的核秒、是否计费及峰值内存可得性。未采集的峰值为 `null`。适用的独立检查墙时仍计入后续运行上限，任务用量按尝试归属；建网内部检查、求解内部重载已在事务时段内，不重复登记。独立回执不证明受控求解。

**独立执行器**：AI 通过 `omp-fluent solve submit <run_dir>` 预检并排队，或切换 `solve` 层后在无连接时用 `solve_control(action="submit", run_dir=...)` 排队。然后用相同 Profile 执行 `python -m omp_fluent_mcp.worker <run_dir>`；已有 Worker 接管则不重复启动。根目录只选可信项目，队列来自各 Run 的 `state.db`，无需保持 AI 客户端。

监控任务即使没有 `figures` 也交付报告。Worker 分开返回 `state`、`delivery`、`evidence_error` 和 `delivery_error`。图件失败仍尝试生成如实说明缺口的报告；`solve run` 对交付或清理失败返回 2，不能据此重提已提交的求解。报告生成不提升数值结论。
终解提交后清理失效不改写提交：`cleanup_error=session_exit_not_verified` 指外部退出未证；`resource_settlement_unverified` 指已知计量失败。重开从作业代次和持久尝试回读，不把二者混入 `delivery_error` 或 `phase=solve` 计时序列。

`solve_control` 的 `pause`、`resume`、`interrupt` 在安全边界生效，不能强制打断单批 RPC。在线暂停仍由原 Worker 续租。`heartbeat_utc` 不是进度；`solve_job.latest` 是最近实测批次。Worker 在设置、有限迭代段、恢复和终解保存间分别提交事务。`segment_batches` 指定每段批数（默认 10）；检查点需保留 Case、Data 和元数据。

认领钉住 Job、Grant、指令、预览、代次、Worker、PID 和进程创建时间。租约过期不能靠心跳复活，进程仍存活或身份无法确认时不得接管。失去所有权后不继续下发工作或补偿；未决外部结果保留不确定状态。确认原 Worker 退出后才可对账：终解已提交则补记 `completed`，段间可信检查点可进入 `resumable`，未决事务转 `unknown-interrupted` 并冻结写入，需带外 `recover-tx`。接管前还要确认原求解进程树退出。`retry` 保留同一 Grant、预览和预算，只允许有证据的空会话或检查点补偿，或从未启动事务和采样的可重试预检失败；人工标记中止不等于补偿成功。

新 v2 规格的各个 `solution.stages[]` 省略 `monitor` 或传 `{}` 时启用联合监控。显式全部设为 `null` 仅保留原生停止，不能用于联合验收。`resample_attempts`（0–5，默认 2）只重读当前步，用尽时暂停，显式继续后最后补读一次。`stagnation_drop` 在新冻结的监控策略中默认为 0.02，范围为 0–0.1。它限制停滞时的两窗均值相对变化，仍用于恢复前的最大残差比检查。

非空 `observables` 取代自动工程量清单。其值为 `{role,field,absolute_tol,relative_tol}`，可选质量加权 `pressure_pa`、`speed_m_s`、`temperature_k`、`mass_fraction`（另需 `species`）或总热流 `heat_rate_w`。`pressure_pa` 可指定第二端口 `reference_role`，计算前者减后者。所有端口的质量流率始终单独检查。

**只读网格规划**：`omp-fluent geometry-features <step> --selectors <json>` 经配置的 `freecadcmd` 提取单个流体实体。选择文件按角色指定 `id`、`area_m2`、`normal` 或 `centroid_m`；缺单位、歧义或重复绑定不自动选择。`mesh_audit(run_dir=..., profile="low_re_feedback")` 与 `omp-fluent mesh-feedback <run_dir>` 按壁面面元数统计 y⁺，优先使用冻结的目标 P95、首层高度与预算。`--target-p95` 和 `--heights <JSON 文件路径>` 仅用于试算，文件按角色给出首层高度（米）；`--remaining-attempts` 和 `--max-cells` 只能收紧预算。共享首层按要求最细的壁面取值，假定摩擦速度不变，每次最多减半。`hold` 不需新 Run；`refine` 且预算允许才可派生，缺证或超限看 `reason`。建议不等于授权。

新发出的回滚或恢复须有非空检查点引用、严格的 `verified=true` 和对应引用的回读。无法确认变更后的补偿时冻结，不用请求值补齐回读。历史 `rolled_back` 可按旧协议解释已有检查点、原终态且未记录 RPC 明细的机器补偿；显式否定、引用冲突、检查点阶段失败和人工处置不能借此重试。PID 仍在但创建时间不同不是原进程已安全退出的凭据。带外事务处置不核销外部占用，也不返还已经记账的恢复尝试。

### 稳态收敛配置与回放

- `solution.residual_scaling` 默认为 `global`，可选 `local` 或 `unscaled`。`normalize_residuals` 默认为 `false`。未缩放和额外归一化必须逐方程显式指定阈值。求解器必须实际采用与配置一致的报告方式、绝对判据及有效的方程监控，设置差异在迭代前报错。
- `solution.residual_criteria` 可覆盖单个方程。兼容输入 `stage.monitor.residual_limits` 需要覆盖所有方程，各阶段和求解器的显式值必须一致。新冻结时记录 `policy_version=3`、`residual_sources` 和相同的阈值副本。版本 2 保持原恢复判定，无版本历史监控按旧取严规则复核，不重写快照。
- `batch_iterations=10`、`window=2`、`min_span_iterations=50`、`consecutive=3`。按实际迭代号保留至少两窗样本，并向前扩展到最短跨度。按采样数平分，奇数时后窗多一个。端口流率默认 `absolute_tol_kg_s=1e-10`、`relative_tol=0.001`。`max_sample_age_s=60`。设置改变、阶段切换、恢复或断点重启时从新样本开始。研究目标可另行阻止停算。
- `solve_job.latest` 及已提交的 `batches[]` 保留 `reasons`、`span_iterations`、`consecutive`、`residual_failures`、`balance_failures`，窗口就绪后有 `stability`。最终重载核对目标量与守恒。验收按原规格回放决策，新记录额外比对稳定性数值。详见[用户指南](../usage/convergence.md)。
- 策略 v3 单独维护逐方程趋势窗，最少 `max(6, 2 × window)` 批且满足实际跨度。`diagnosis.evidence` 中 `residual:` 项使用残差与阈值之比，工程量使用自身单位。`flux_audit` 重算并比对诊断，记忆内容不参与数值判断。详见[PyFluent 演示中心](../../demo/README.md)。
- `solve_monitor.diagnosis` 汇总最后的决策、信号和来源。`worker_sample` 取后台作业最近一次采样，中断或阻塞状态优先于该采样的停止决定，另查作业时效。`last_committed` 取已提交记录的末批。无诊断为 `unknown`。`diagnostic_memory.onset` 随采样入账，`memory_query(mode="history")` 仅展示新信号组合的摘要回执。阶段推荐附加 `memory.convergence`，受项目范围和覆盖规则约束。
- 热流工况显式给端口 `temperature_k`、壁面 `heat_flux_w_m2`。零注入组分只有预先指定 `species_absolute_tol_kg_s` 才可按绝对量判定。`resources` 支持 `max_wall_seconds` 和 `min_free_disk_gb`。恢复只在已实测的松弛操作、`recover` 授权和冻结单变量序列同时具备时开放。

`solve_monitor(run_dir=...)` 的 `last_committed` 为已提交的终态证据，不代表在线数据。`flux_audit(run_dir=..., observed_metrics={})` 根据登记文件重新验哈希。稳态无源组分采用有符号对流通量，不代表含扩散源项的总平衡；热流按所有端口和壁面的有符号总热流之和除以壁面热流绝对值之和，零分母为 `UNKNOWN`。非空调用者指标仅供探索。`solution.initial_relaxation` 可为 SIMPLE/SIMPLEC 指定一个初始松弛参数；未验证组合只能按独立资格流程试算。初始设置不等于发散后恢复。

- 执行或回读失败触发自动回滚；
- 若崩溃或回滚未能回读证实，事务必须转入 **`unknown-interrupted`** 并冻结后续写入，待确认无活跃所有者及外部求解进程后经 MCP `recover_tx` 或 CLI 对账：
  `omp-fluent recover-tx <run-dir> --tx <tx_id> --resolution <rollback-verified|mark-aborted|reconciled> --operator <name>`。
- `status` 保留 v3 历史值。按 `outcome` 区分 `rollback_verified`（机器补偿）、`rollback_unverified`（缺证）、`operator_aborted`、`operator_rollback_attested`、`operator_reconciled`。后三者是人工处置，不是可自动重试的补偿或 Worker 的终解提交。恢复写入不等于允许重算。

### 受控三维网格

`api_discover(path="simulation_spec")` 查看完整字段。先登记输入、确认单一流体域与 SI 物理量，设定 `resources.max_wall_seconds`、`min_free_disk_gb`、内存和核数，再创建 Run。各路线均设置 `mesh.method`、`profile`、`max_cells`。新建算例见 `demo/run_pyfluent_demos.py`。

- STEP：`source.kind=step`，`coord_unit` 与文件声明一致。配置 FreeCADCmd。`selectors` 是角色到面选择器数组的映射，按 CAD 全局 SI 坐标选面，曲面需明确 `surface` 或 `id`。`remaining_wall` 必须显式指定，所有未选面归该壁。多面角色合为一个区，只施加一次流量。歧义、重复或端口面积/质心/法向不符时阻断。`tolerance` 为相对几何误差；`min_size_m`、`max_size_m`、`first_height_m` 均用米，另设 `layers`、`growth`。`mesh-layers <json>` 根据流动量级估算首层并检查两侧层厚是否挤占 `gap_m`；平行面间隙只是候选，不是曲面最小距离证明。
- `fluent-watertight-polyhexcore` 采用 SP0 表面分区，按包围盒和面积匹配，保留分开的端口。`gmsh-hxt-bl-poly` 需安装 `meshing` 依赖，支持简单平面端盖、法向棱柱和 HXT；离线生成后需 Fluent 转多面体，前后核验各区面积与体积。`external-mesh-import` 采用米制 Fluent 网格，要求声明 `producer_tool`、`topology`（`hex`、`tet`、`prism`、`poly`、`mixed`），不需要生成参数。
- v2 STEP 实际建网前先执行 `omp-fluent mesh-build <run_dir> --prepare-cad`。该步骤调用 FreeCADCmd 检查冻结几何，按 Run 绑定审查结果；已绑定时复核复用。冷启动研究点在正式执行时自动准备，暖启动只读父终解。纯预览不启动 CAD 程序。
- `omp-fluent mesh-build <run_dir>` 预览，附加 `--preview-sha256 <摘要> --key <幂等键>` 时核对摘要、自动准入并执行。受控 `setup/mesh/<method>/<tx_id>/` 下的 `volume.cas.h5`、`selected.json`、`quality.json`、`native-check.trn`、`native-quality.trn`、`ranges.json` 组提交。求解端重验冻结来源、拓扑映射、面积及质量，不按目录或文件名选网。常规单元读原生等角偏斜；多面体另取 `1−最小正交质量` 与普通单元等角偏斜的较大值。CFF 面中心偏移比可能大于 1，不是偏斜角；缺原生指标的离线分析不自动晋级。
- STEP 预览中的 `mesh_sizing` 给出等体积立方体数量和预算对应的边长；Gmsh 另估算等边三角形铺壁的棱柱数。两者不能直接相加，也不是最终多面体数。相同快照与 Profile 已有最终网格超限记录时，重新预览或提交会在生成前阻断；应改尺寸或预算并新建 Run。旧回执未记录单元数时显示 `null`。
- `mesh-estimate <run_dir> ... --cells N --stage mesh` 从已核验的网格提交估算网格阶段的采样内存、工作目录磁盘量和耗时，无须求解。默认 `--stage solve` 只使用终解数据。以首个 Run 的配置为准，`excluded_samples` 为配置不匹配的样本数。
- `omp-fluent mesh-derive <run_dir> <child_id>` 复核独立 STEP 父解的联合收敛、端口通量和守恒，按冻结预算与实测壁面 P95 调整首层。`--method gmsh-hxt-bl-poly --field <speed|temperature|物种名|reverse>` 由实际场选择局部球形尺寸控制，回流另传 `--axis x y z` 单位向量。子 Run 不继承授权，重新预览、网格验收和提交求解。`mesh-compare <run_A> <run_B>` 要求相同源几何、端口选择、物理与求解策略；`second_minus_first` 为 B 减 A，含单元数、冻结监控量、分壁面 P95 和按边界面计数的邻接单元均压差；不能替代压降积分或 GCI。`mesh-estimate <run_dir> ... --cells N` 给同配置历史采样内存、终产磁盘和时间的线性外推，不保证峰值。

## 4. `BatchSubprocessRunner`

PyVista、ParaView `--batch`、DPF、Gmsh 等重型/外部任务统一经 `AsyncJob` + 批量 `job.json`/`result.json` + Windows Job Object 执行，进程完成即退出释放全部内存与句柄，超时严禁盲重跑。

## 5. 多工况与网格研究

`omp-fluent study create <project> --plan <json>` 读取已有监控策略的稳态 v2 基准。计划格式见 [公开示例](../../demo/basic-flow-heat-mixing/03-parametric-static-mixer/study_plan.json)。`variables` 指定边界角色、既有 SI 字段及上下界；`points` 是允许组合的完整清单，不做隐式笛卡尔积。`scale` 同比缩放 STEP 全局尺寸、首层和局部目标尺寸，保持几何、层数及局部区域不变。非 STEP 只允许 1。核秒预算按各点最大核数 × 每阶段时限 ×（求解 + 是否划网格）预留，不足时整组拒绝。已冻结的同名研究不能改计划。

**成员身份与重开**：以控制 Run 的出生事实、冻结定义及清单顺序校验设计点，跨项目只接受显式引用。区域研究先登记冷启动分支，最后在首点发布完整定义；缺根、被替换或请求改变时，准入、预览和结果复核都会阻断。旧的单点登记只解释本点，不能补造分母或取得新执行权。报告重新核验点、终解与选择依据；受控发布时若成员改变，拒绝发布并保留旧版。无关 Memory 不参与比较。

`runs/.omp-advance-*.lock` 是按成员分开的启动器锁。文件保留，持锁进程退出后由系统释放；文件存在不表示正在执行。不要删除锁文件来解锁，其他成员仍可独立推进。

**结果与成本**：`study run/report` 与队列响应的 `usage` 是指定成员的当前投影；`execution_seconds` 加总执行时间，`active_wall_seconds` 合并重叠区间，`core_seconds` 是分配核秒，`delivery` 是其中的交付子集。缺账或尚未结算时不确定的总量为 `null`，`measured` 仅列可核实小计，不按零补齐。研究报告的动态用量与当前评价不写进已封存的比较数据。手动子集不能代表整组；只有可从冻结选择过程重现的自适应排除才从应比较集合中扣除，原始计划仍列全。

- 以下 `<control>` 是创建结果中的控制 Run 路径。`study propose <control> [--point NAME]` 只发起提案，不是执行前置步骤。`warm_from` 只能指向在先、同尺度、已完成且证据完整的冷启动点。热启动读取父终产对，核对设置后只改变指定边界，不重新初始化，不自动退回冷启动。
- `study run <control> [--point NAME]` 按点自动准入、串行调用网格事务和隔离 Worker。重复调用跳过已完成点；`--resume` 显式续接已对账的 `resumable`，或对尚无任何求解事务的准入失败重新核验后排队。失败或受阻点保留在分母，退出码 2 表示未全部完成。变更设计或重试失败的网格要另立研究。
- `study report <control>` 只读重算。`--plot` 单独为控制 Run 准入 `deliver`，需要 `figures` 依赖；写入 `result/metrics/study.json`、PNG、PDF 及清单。平面端口共用局部基底、物理尺度和色标，非平面不做投影。仅 `qualified` 点参与校准和组合图，不等同于物理签核。
- `pressure_drop` 为角色端面静压减参考端面静压，`mass_flow` 为入正出负净质量流率。`area` 用面面积，`mass` 平均用面质量通量绝对值。`uniformity` 为 1 减组分质量分数加权平均绝对偏差除以两倍加权均值。零分母或缺面数据不插补。`measurement` 与 `measurement_uncertainty` 按目标原单位成对提供；模型误差未知，不由网格差反推。
- 新研究末阶段直接用分段 Case/Data 检查所有目标的 `iteration_window` 个独立步号。常规批次保存检查点，单变量恢复试算保持原子性；重启或恢复后重新积累窗口。即使残差与守恒已通过，只要任一目标极差超过 `iteration_abs_tol` 就继续算，直到联合通过或原预算耗尽。回放按末段文件重算，不把迭代上限当收敛。旧研究不追认在线控制。
- 只比较同工况的系统加密冷启动点。极差是诊断，不是误差上界。极差、相邻网格差占比、有效加密比、壁面、守恒、单调性或阶次不满足时只给敏感性。全部目标细网格 GCI 达到 `gci_limit_pct` 后才给候选；若中网格也全部满足，取两者中实测划网格与求解核秒和较小者。不代表工程验证。

### 自适应网格与试验筛选

`study preview <project> --plan <json>` 只读列出冻结矩阵、摘要和预留核秒。`study create` 之后按上面的流程逐点执行。两种研究分开建：

- **自适应**：设 `adaptive_mesh: true`，STEP 下给至少三个同一工况、不同 `scale` 的冷启动候选。湍流必须冻结 `first_height_limit_m`（允许的首层几何高度，不是实测 y⁺）。用 `study run <control>` 整组调度。从最粗网格开始，按实测 `h=(V/N)^(1/3)` 对尺寸倍率的响应预测下一档，优先选接近目标的更细候选。仅 `h` 之比达到 `min_ratio` 才接纳；未达到就消耗该候选，跳档但不修改计划。选够三套后才求解，缺额报 `candidate_budget_exhausted`。`mesh_selection` 保留试探顺序、预测和实测值，未选点不冒充已完成。已证实回滚的质量/首层拒绝或启动前内存准入拒绝可排除该候选；每次新启动独立检查资源，其他异常停机。近壁 y⁺ 仍须求解后核验。
- **筛选**：固定已登记网格，用 `sampling` 替代 `points`，见 [公开样例](../../demo/basic-flow-heat-mixing/03-parametric-static-mixer/sampling_plan.json)。`method` 为 `lhs` 或 `sobol`（后者 `count` 为 2 的整数次幂）；按变量名排序、固定 `seed` 仅抽一次，保留原序号、SciPy 版本和筛除理由。每条输入约束为 `Σ coefficients[k] × x[k] ≤ upper`，按 SI 填写。拒绝后不补抽，剩余样本不保证原分层性质。仅入选点预留核秒。
- `sampling.goals` 按目标名指定 `direction: min|max` 和可选的 `lower`、`upper`。`study report` 的 `screening` 仅比较相同配置、联合通过、窗口稳定且满足输出约束的实算值；失败、未完成和越限点不消失。`observed_pareto` 是已观测非支配集，不是全局最优或可交付的推荐；优化前需网格无关性和守恒基准，最终候选须独立高精度复算。

## 双频检查、对照与持续负载

- `solution.stages[].monitor.segment_batches` 是每个安全段最多包含的批数，设 1 可逐批保留完整检查点。原生质量流量、适用的温度和组分、指定观测量、质量加权压差按 `batch_iterations` 采样。原生目标未稳可阻止提前结束，不能判定通过。临近残差达标、重采样、异常警告、恢复或预算到达时提前落盘；硬故障不保存坏状态，回滚到已核验检查点。面均压、均匀度等非等价量只用 CFF。最终研究窗口要求连续批次，不能跨过未存盘批、重启或调参。`methods.settings_audit` 记录启用方程、材料、闭合、松弛、耦合和格式等的设置检查；末阶段禁止一阶迎风。
- `study plan-experiments <control> --plan <json>`：传 `survey`（单点 `diagnose` 配置，不带比较点）、`max_jump_fraction`（超过跳变限值的相邻对占比警戒线）、`max_core_seconds`（新增几何试验可预留核秒）；可选 `extension_m`、`max_regions`。可配 `--compare-control` 引入同一父点的模型对照。输出假设、触发原因、加密球、移动距离和预算状态，不修改几何或启动仿真。迭代反馈仍使用 `study feedback`，换网格方法需同方法对照，另建项目、登记几何并按任务范围重新准入。
- `study compare-sections <control> --compare-control <variant> --plan <json>`：传 `survey`、`other_point` 和 `factor`（`extension` 另给正的 `extension_m`，或 `local_sizing`）。限同策略、同物理、同目标且合格的三维独立冷启动 STEP 点。延长等截面出口时，距离从新出口回退原值加延长量，压降取相邻共同切面差，不直接减不同出口位置的表压。端口、体积与采样闭合不是 CAD 完全相同的证明，重划网格仍带来不确定性。
- `study endurance <control> --plan <json>`：传 `point`、`min_cells`、`min_iterations`、`min_active_seconds` 和 `min_segments`（至少 2）。只复核单代 Worker 已提交的分段，要求保留检查点、转录日志及终解。有效时长为迭代和采样计时之和，不拿空闲时间、续租次数或时间上限充数。`status: ok` 仅表示达到所列负载与资源要求，收敛看 `stops` 和 `study report`；不同于物理签核。

### 网格反馈、模型对照与截面诊断

`study report` 的 `grids[].metrics` 按实际尺度顺序给出序列类型和两对窗口极差。`feedback` 列出需续算的点、各目标极差上限、是否需要补充更细网格。极差过大时先减少迭代误差，再用新值重新比较；零差异不分配零容差。非单调、阶数越界、局部球形加密或证据不全时不外推。`additional_grid_required` 是补网建议，不允许自动越过已批准的网格或预算。

以下命令的路径均为原研究的控制 Run。前两条按计划冻结**新**研究；对新控制 Run 直接使用 `study run` 逐点自动准入和执行，再用 `study report` 复核。无需 `study propose` 或逐点审批。不改变原计划、物理参数或已提交文件。

- `omp-fluent study feedback <control> --plan <json>`：例如 `{"name":"refine-error","family":0,"iterations":30,"seconds":180}`。`family` 为报告中三网格组的零基下标。每对极差之和不得超过目标差绝对值乘 `max_iteration_fraction`；各点最多分一半，取相邻约束及原阈值的最小值。只续算超限对的成员，仅支持无自动调参的单阶段冷启动父点，重载父终解而不初始化。单点不突破原迭代余量；总核秒按原计划减去已预留的执行上限，自适应研究在选定网格后只扣三套求解及全部候选划网格预算。原研究只允许一次不可变反馈分配。预算耗尽、未达标或接续步号不符均不替换为旧结果冒充通过。
- `omp-fluent study models <control> --plan <json>`：例如 `{"name":"closures","point":"base","turbulence":["sst-k-omega","k-epsilon-realizable"],"schmidt":[0.5,0.7],"max_core_seconds":3600}`。在同一合格父点原始网格上冷启动全部组合。Realizable k-ε 使用增强壁面；切换耗散方程时保留对应误差限。混合物需明确给出正的湍流 Schmidt 数序列，非混合物省略。`contrasts` 仅比较可比、合格且只改变一个因素的点，差值为后者减前者；超出两窗口极差之和不代表统计显著性。
- 模型对照要求单阶段、二阶基准，显式继承各方程格式，终解重载核对。`study report <control> --compare-control <other>` 可只读比较同项目、同父点的两个模型研究。缺证、一阶、未达门禁点列入 `excluded`，不参与差值。`status: ok` 表示有可比对，不表示实验矩阵齐全。
- `omp-fluent study diagnose <control> --plan <json>`：仅离线，例 `{"point":"coarse","compare":["medium","fine"],"outlet":"exit","species":"tracer","normal":[1,0,0],"upstream_m":[0.3,0.2,0.1],"reverse_limit":0.001,"profile_tol":0.05,"flux_tol":0.05,"jump_limit":0.05,"bins":4}`。点名和出口角色取自研究定义；二维给两个方向分量，无组分时省略 `species`。需指定平面出口外向单位法线及从远到近至少三个正距离。选等截面直段，避免切到其他支路。切面采用单元常值、顺流质量加权；二维按单位深度。回流比是反向质量流量除以正向流量，另列反向面积占比。末三截面比较归一化速度剖面、压梯、面积、组分均匀度及相对出口的通量偏差。无告警不证明出口位置无关，应以延长域对照验证。

梯度基于相邻单元面心平均位置；`jump_limit` 是质量分数跳变绝对值。网格 Péclet 用速度沿中心连线的投影和分子加湍流扩散系数计算；`Pe/2` 仅为一阶迎风等效扩散尺度，并非已使用格式的误差。出口按相同物理坐标分带，跨带面按面积分摊；贡献之和只对应目标的出口项，不能解释为局部加密的因果效应。

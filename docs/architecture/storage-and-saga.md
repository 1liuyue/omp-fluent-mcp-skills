# 存储、投影与 Saga 补偿事务契约（v4.2）

## 1. 本地写入真源（SQLite `RunStore`）

- 路径：`<run-dir>/.evidence/state.db`。
- 本地 NTFS/ext4 启用 `journal_mode=WAL`、`synchronous=FULL`、`busy_timeout=5000`、`BEGIN IMMEDIATE`，每次操作后及时关闭连接句柄；归档前执行 `PRAGMA wal_checkpoint(TRUNCATE)`。
- 若检测到 OneDrive/Dropbox 等同步盘目录，发出告警并允许降级为 `journal_mode=DELETE`；UNC 路径一律拒绝。
- 内置 `PRAGMA user_version` 迁移表与 `projection_dirty` 标志。

### 项目运行与独立运行

`omp-fluent init-run --project-dir <project_dir> --run-id <run_id> --decision ...`、位置参数 `<project_dir>/runs/<run_id>` 和 MCP `create_run` 的同一路径均使用项目初始化。先登记输入、确认 `project.json`，再创建空的运行目录。项目运行校验输入清单、冻结规格并同时锚定源文件和快照摘要。更改输入、清单或项目规格后应新建 Run，不在原 Run 重新冻结。旧运行与独立目录仍可离线查看；未具备项目绑定的运行不能用于 MCP 实机写入。

## 2. 只读投影

- 根目录 `run.json`、`manifest.json`、`README.md`、`.evidence/events.jsonl` 与 `runs/INDEX.md` 均由 `state.db` 确定性导出为只读投影，全部 JSON 强制包含 `schema_version`。
- 业务代码严禁绕过 `state.db` 直接改写投影文件；未在 `state.db` 登记的孤儿回执一律报 `integrity_error`，严禁回退读取制造假成功。

## 3. 外部 Fluent 补偿事务（Saga）

Fluent gRPC 位于 SQLite 事务边界之外，**不存在跨进程 ACID**。写入管线固定为：

`dry_run → preview_sha256 → Permission Grant 校验 → state.db 写 pending → checkpoint → apply → readback → verify → state.db 提交 committed`

预览和提交均需传入相同的 `patch` 和相同的边界面积依据；预览不再写入面积缓存。只接受支持的设置，`iterations` 为正整数，`velocity_m_s` 或 `mass_flow_kg_s` 需提供明确 `boundary`。`expected_readback` 可追加断言，不能替换必检值。旧预览在升级后须重新生成。

`mesh_audit` 与 `recovery_diagnose` 只读。以下独占 Patch 均按正常事务预览、授权、提交，不能与其他修改合并：

- `mesh` 层 `{"build_mesh":true}`，由冻结的 v2 `mesh` 决定路线和物理角色，禁止另传面积。独立会话，需 `mesh`、`qualify`；只有质量、回读及文件摘要通过才可用 `solve_spec` 冷启动。

- `mesh` 层 `{"register_boundary_areas":true}`，另传 `boundary_areas`（m²）。写入与事务回执一起提交；切换求解器也需 `mesh` 授权。
- `solve` 层可单独预览 `{"initialize":"hybrid"}`、`{"initialize":"standard"}` 或 `{"save_reload":true}`。初始化须符合冻结规格，续算禁止重新初始化。`solve_control` 的 `initialize`、`hybrid_initialize`、`standard_initialize` 和 `save_reload` 只返回预览。将返回的 `patch`、`preview_sha256` 连同同一 `run_dir` 和新的 `idempotency_key` 提交给 `cfd_transaction` 才执行。重试同一操作复用原键。
- 手工快照存入 `solve/snapshots/<tx_id>/`。重载与回读核验通过后，Case、Data 和回执随事务一次登记，保留 `solve/final/` 下的正式终解。手工操作本身不能证明求解完成。
- 实机 `connect` 在启动前校验 v2 和 v3 的冻结规格、所需 Grant、事务冻结状态和资源预算。离线预览无需启动 Fluent。
- `solve` 层 `{"recovery":{"symptom":"oscillation","current_residual":0.01,"proposed_changes":{"urf_momentum":0.5}}}`。执行前重新读预算并实际建立检查点；重放同一已提交幂等键不重复扣次。
- `solve` 层 `{"load_source":true}`。`api_discover(path="simulation_spec")` 导出 v2 项目格式。先登记非空 `.msh.h5` 或 `.cas.h5`，把登记的 `rel_path`、`sha256` 和维度、坐标单位填入 `source`。目前仅载入米制坐标，二维需声明平面厚度，裸 Case 不等于已求解，不接受调用者指定的外部路径。`connect` 使用冻结维度、`mode="solver"`、不超过 `resources.max_cores` 的 `cores`，工作目录固定在 Run 内。

`api_discover()` 搜索工具目录；`api_discover(capabilities=true, dimension=2)` 查主机能力。`declared_offline` 不等于可实算。SP0 实测方在 Profile 目录保存独立 `operation-evidence.json`，顶层为 `profile_sha256`（锁文件字节摘要）、`build_id`、`pyfluent_version`、`operations`。每个实测项记录 `operation`、`mode`、`dimension`、`tested_utc`、`run_id` 和布尔 `live_solve`、`readback_verified`。该文件由主机维护，不由 MCP 生成；换 Profile、客户端或工具面后重新验证，旧回执不放行。许可另以 `PROBE_PASS` 判定。
`source.kind="case_data"` 要求同目录同名 `.cas.h5`、`.dat.h5`（均已登记），`data_rel_path`、`data_sha256` 和 `solution.initialization="resume"`。加载前校验内部 Case 引用、版本、维度、网格和每个必需场的分片区间、有限性与物种顺序。另支持米制 Fluent `.msh`。

`solve` 层 `{"solve_spec":true}` 从冻结源开始，依次按 `solution` 初始化或续算、执行各阶段、保存重载并提取通量。`iterations` 为各阶段上限，是否提前收敛由实际残差记录决定。未实测操作只能由独立的带外 `solve` + `qualify` 联合授权试算，不能由普通写授权提权。仅通过公开基准判据、终产物摘要和事务回读的操作才进入本机证据表。资格验证不代替人工物理签核。

**独立执行器**：新建 v2 Run 并带外批准 `solve`（冻结了 `figures` 时还需 `deliver`），切换 `solve`，在无连接时用 `solve_control(action="submit", run_dir=...)` 排队。独立终端在相同 Profile 目录执行 `python -m omp_fluent_mcp.worker <run_dir>`，或使用 `--watch <trusted_root>` 常驻串行调度、`--drain <trusted_root>` 处理一次。根目录只选可信项目，队列来自各 Run 的 `state.db`。单核运行，无需保持 AI 客户端。

`solve_control` 的 `pause`、`resume`、`interrupt` 在安全边界生效，不强制打断单批 RPC。`solve_monitor` 的 `solve_job.latest` 是最近实测批次，`heartbeat_utc` 仅表明续租；`completed` 只代表求解事务提交。监控型 Worker 在设置、有限迭代段、恢复和终解保存之间分别提交事务。`segment_batches` 指定每段批数（默认 10）；检查点需保留 Case、Data 和元数据。段间失联经对账进入 `resumable` 后，确认原进程树已退出，再显式 `resume` 和启动 Worker。`retry` 要求相同授权和预览、已验证回滚到空会话或上一可续接检查点；仅在原 Worker 已退出且没有任何求解事务或采样时，允许对准入失败重新排队。`unknown-interrupted` 仍需带外对账。

新 v2 规格的各个 `solution.stages[]` 省略 `monitor` 或传 `{}` 时启用联合监控。显式全部设为 `null` 仅保留原生停止，不能用于联合验收。`resample_attempts`（0–5，默认 2）只重读当前步，用尽时暂停，显式继续后最后补读一次。`stagnation_drop` 在新冻结的监控策略中默认为 0.02，范围为 0–0.1。它限制停滞时的两窗均值相对变化，仍用于恢复前的最大残差比检查。

非空 `observables` 取代自动工程量清单。其值为 `{role,field,absolute_tol,relative_tol}`，可选质量加权 `pressure_pa`、`speed_m_s`、`temperature_k`、`mass_fraction`（另需 `species`）或总热流 `heat_rate_w`。`pressure_pa` 可指定第二端口 `reference_role`，计算前者减后者。所有端口的质量流率始终单独检查。

**只读网格规划**：`omp-fluent geometry-features <step> --selectors <json>` 经配置的 `freecadcmd` 提取单个流体实体。选择文件按角色指定 `id`、`area_m2`、`normal` 或 `centroid_m`；缺单位、歧义或重复绑定不自动选择。`mesh_audit(run_dir=..., profile="low_re_feedback")` 与 `omp-fluent mesh-feedback <run_dir>` 按壁面面元数统计 y⁺，优先使用冻结的目标 P95、首层高度与预算。`--target-p95` 和 `--heights <JSON 文件路径>` 仅用于试算，文件按角色给出首层高度（米）；`--remaining-attempts` 和 `--max-cells` 只能收紧预算。共享首层按要求最细的壁面取值，假定摩擦速度不变，每次最多减半。`hold` 不需新 Run；`refine` 且预算允许才可派生，缺证或超限看 `reason`。建议不等于授权。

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
- 若崩溃或回滚未能回读证实，事务必须转入 **`unknown-interrupted`** 并冻结后续写入，待人工核查现场后执行：
  `omp-fluent recover-tx <run-dir> --tx <tx_id> --resolution <rollback-verified|mark-aborted|reconciled> --operator <name>`。

### 受控三维网格

`api_discover(path="simulation_spec")` 查看完整字段。先登记输入、确认单一流体域与 SI 物理量，设定 `resources.max_wall_seconds`、`min_free_disk_gb`、内存和核数，再创建 Run。各路线均设置 `mesh.method`、`profile`、`max_cells`。新建算例见 `demo/run_pyfluent_demos.py`。

- STEP：`source.kind=step`，`coord_unit` 与文件声明一致。配置 FreeCADCmd。`selectors` 是角色到面选择器数组的映射，按 CAD 全局 SI 坐标选面，曲面需明确 `surface` 或 `id`。`remaining_wall` 必须显式指定，所有未选面归该壁。多面角色合为一个区，只施加一次流量。歧义、重复或端口面积/质心/法向不符时阻断。`tolerance` 为相对几何误差；`min_size_m`、`max_size_m`、`first_height_m` 均用米，另设 `layers`、`growth`。`mesh-layers <json>` 根据流动量级估算首层并检查两侧层厚是否挤占 `gap_m`；平行面间隙只是候选，不是曲面最小距离证明。
- `fluent-watertight-polyhexcore` 采用 SP0 表面分区，按包围盒和面积匹配，保留分开的端口。`gmsh-hxt-bl-poly` 需安装 `meshing` 依赖，支持简单平面端盖、法向棱柱和 HXT；离线生成后需 Fluent 转多面体，前后核验各区面积与体积。`external-mesh-import` 采用米制 Fluent 网格，要求声明 `producer_tool`、`topology`（`hex`、`tet`、`prism`、`poly`、`mixed`），不需要生成参数。
- `omp-fluent mesh-build <run_dir>` 预览，获批后附加 `--preview-sha256 <摘要> --key <幂等键>`。`setup/mesh/<method>/<tx_id>/selected.json` 仅为回执；只有台账提交且实时哈希匹配的 `volume.cas.h5` 是求解输入。常规单元读原生等角偏斜；多面体另取 `1−最小正交质量` 与普通单元等角偏斜的较大值。CFF 面中心偏移比可能大于 1，不是偏斜角；缺原生指标的离线分析不自动晋级。
- STEP 预览中的 `mesh_sizing` 给出等体积立方体数量和预算对应的边长；Gmsh 另估算等边三角形铺壁的棱柱数。两者不能直接相加，也不是最终多面体数。相同快照与 Profile 已有最终网格超限记录时，重新预览或提交会在生成前阻断；应改尺寸或预算并新建 Run。旧回执未记录单元数时显示 `null`。
- `mesh-estimate <run_dir> ... --cells N --stage mesh` 从已核验的网格提交估算网格阶段的采样内存、工作目录磁盘量和耗时，无须求解。默认 `--stage solve` 只使用终解数据。以首个 Run 的配置为准，`excluded_samples` 为配置不匹配的样本数。
- `omp-fluent mesh-derive <run_dir> <child_id>` 复核独立 STEP 父解的联合收敛、端口通量和守恒，按冻结预算与实测壁面 P95 调整首层。`--method gmsh-hxt-bl-poly --field <speed|temperature|物种名|reverse>` 由实际场选择局部球形尺寸控制，回流另传 `--axis x y z` 单位向量。子 Run 不继承授权，重新预览、网格验收和提交求解。`mesh-compare <run_A> <run_B>` 要求相同源几何、端口选择、物理与求解策略；`second_minus_first` 为 B 减 A，含单元数、冻结监控量、分壁面 P95 和按边界面计数的邻接单元均压差；不能替代压降积分或 GCI。`mesh-estimate <run_dir> ... --cells N` 给同配置历史采样内存、终产磁盘和时间的线性外推，不保证峰值。

## 4. `BatchSubprocessRunner`

PyVista、ParaView `--batch`、DPF、Gmsh 等重型/外部任务统一经 `AsyncJob` + 批量 `job.json`/`result.json` + Windows Job Object 执行，进程完成即退出释放全部内存与句柄，超时严禁盲重跑。

## 5. 多工况与网格研究

`omp-fluent study create <project> --plan <json>` 读取已有监控策略的稳态 v2 基准。计划格式见 [公开示例](../../demo/basic-flow-heat-mixing/03-parametric-static-mixer/study_plan.json)。`variables` 指定边界角色、既有 SI 字段及上下界；`points` 是允许组合的完整清单，不做隐式笛卡尔积。`scale` 同比缩放 STEP 全局尺寸、首层和局部目标尺寸，保持几何、层数及局部区域不变。非 STEP 只允许 1。核秒预算按各点最大核数 × 每阶段时限 ×（求解 + 是否划网格）预留，不足时整组拒绝。已冻结的同名研究不能改计划。

- 以下 `<control>` 是创建结果中的控制 Run 路径。`study propose <control> [--point NAME]` 只发起提案；操作者按 Run 独立执行 `omp-fluent grant approve <run> --nonce <nonce> --grantor <operator> --require-tty`。控制 Run 的 `deliver` 单独申请。`warm_from` 只能指向在先、同尺度、已完成且证据完整的冷启动点；先完成父点再申请子授权。热启动读取父终产对，核对设置后只改变指定边界，不重新初始化，不自动退回冷启动。
- `study run <control> [--point NAME]` 串行调用网格事务和隔离 Worker。重复调用跳过已完成点；`--resume` 显式续接已对账的 `resumable`，或对尚无任何求解事务的准入失败重新核验后排队。失败或待授权点保留在分母，退出码 2 表示未全部完成。变更设计或重试失败的网格要另立研究。
- `study report <control>` 只读重算。`--plot` 需控制 Run 的 `deliver` 授权和 `figures` 依赖；写入 `result/metrics/study.json`、PNG、PDF 及清单。平面端口共用局部基底、物理尺度和色标，非平面不做投影。仅 `qualified` 点参与校准和组合图，不等同于物理签核。
- `pressure_drop` 为角色端面静压减参考端面静压，`mass_flow` 为入正出负净质量流率。`area` 用面面积，`mass` 平均用面质量通量绝对值。`uniformity` 为 1 减组分质量分数加权平均绝对偏差除以两倍加权均值。零分母或缺面数据不插补。`measurement` 与 `measurement_uncertainty` 按目标原单位成对提供；模型误差未知，不由网格差反推。
- 新研究末阶段直接用分段 Case/Data 检查所有目标的 `iteration_window` 个独立步号。常规批次保存检查点，单变量恢复试算保持原子性；重启或恢复后重新积累窗口。即使残差与守恒已通过，只要任一目标极差超过 `iteration_abs_tol` 就继续算，直到联合通过或原预算耗尽。回放按末段文件重算，不把迭代上限当收敛。旧研究不追认在线控制。
- 只比较同工况的系统加密冷启动点。极差是诊断，不是误差上界。极差、相邻网格差占比、有效加密比、壁面、守恒、单调性或阶次不满足时只给敏感性。全部目标细网格 GCI 达到 `gci_limit_pct` 后才给候选；若中网格也全部满足，取两者中实测划网格与求解核秒和较小者。不代表工程验证。

### 自适应网格与试验筛选

`study preview <project> --plan <json>` 只读列出冻结矩阵、摘要和预留核秒。`study create` 之后按上面的流程逐点授权。两种研究分开建：

- **自适应**：设 `adaptive_mesh: true`，STEP 下给至少三个同一工况、不同 `scale` 的冷启动候选。湍流必须冻结 `first_height_limit_m`（允许的首层几何高度，不是实测 y⁺）。用 `study run <control>` 整组调度。从最粗网格开始，按实测 `h=(V/N)^(1/3)` 对尺寸倍率的响应预测下一档，优先选接近目标的更细候选。仅 `h` 之比达到 `min_ratio` 才接纳；未达到就消耗该候选，跳档但不修改计划。选够三套后才求解，缺额报 `candidate_budget_exhausted`。`mesh_selection` 保留试探顺序、预测和实测值，未选点不冒充已完成。已证实回滚的质量/首层拒绝或启动前内存准入拒绝可排除该候选；每次新启动独立检查资源，其他异常停机。近壁 y⁺ 仍须求解后核验。
- **筛选**：固定已登记网格，用 `sampling` 替代 `points`，见 [公开样例](../../demo/basic-flow-heat-mixing/03-parametric-static-mixer/sampling_plan.json)。`method` 为 `lhs` 或 `sobol`（后者 `count` 为 2 的整数次幂）；按变量名排序、固定 `seed` 仅抽一次，保留原序号、SciPy 版本和筛除理由。每条输入约束为 `Σ coefficients[k] × x[k] ≤ upper`，按 SI 填写。拒绝后不补抽，剩余样本不保证原分层性质。仅入选点预留核秒。
- `sampling.goals` 按目标名指定 `direction: min|max` 和可选的 `lower`、`upper`。`study report` 的 `screening` 仅比较相同配置、联合通过、窗口稳定且满足输出约束的实算值；失败、未完成和越限点不消失。`observed_pareto` 是已观测非支配集，不是全局最优或可交付的推荐；优化前需网格无关性和守恒基准，最终候选须独立高精度复算。

## 双频检查、对照与持续负载

- `solution.stages[].monitor.segment_batches` 是每个安全段最多包含的批数，设 1 可逐批保留完整检查点。原生质量流量、适用的温度和组分、指定观测量、质量加权压差按 `batch_iterations` 采样。原生目标未稳可阻止提前结束，不能判定通过。临近残差达标、重采样、异常警告、恢复或预算到达时提前落盘；硬故障不保存坏状态，回滚到已核验检查点。面均压、均匀度等非等价量只用 CFF。最终研究窗口要求连续批次，不能跨过未存盘批、重启或调参。`methods.settings_audit` 记录启用方程、材料、闭合、松弛、耦合和格式等的设置检查；末阶段禁止一阶迎风。
- `study plan-experiments <control> --plan <json>`：传 `survey`（单点 `diagnose` 配置，不带比较点）、`max_jump_fraction`（超过跳变限值的相邻对占比警戒线）、`max_core_seconds`（新增几何试验可预留核秒）；可选 `extension_m`、`max_regions`。可配 `--compare-control` 引入同一父点的模型对照。输出假设、触发原因、加密球、移动距离和预算状态，不修改几何或启动仿真。迭代反馈仍使用 `study feedback`，换网格方法需同方法对照，另建项目、登记几何和独立授权。
- `study compare-sections <control> --compare-control <variant> --plan <json>`：传 `survey`、`other_point` 和 `factor`（`extension` 另给正的 `extension_m`，或 `local_sizing`）。限同策略、同物理、同目标且合格的三维独立冷启动 STEP 点。延长等截面出口时，距离从新出口回退原值加延长量，压降取相邻共同切面差，不直接减不同出口位置的表压。端口、体积与采样闭合不是 CAD 完全相同的证明，重划网格仍带来不确定性。
- `study endurance <control> --plan <json>`：传 `point`、`min_cells`、`min_iterations`、`min_active_seconds` 和 `min_segments`（至少 2）。只复核单代 Worker 已提交的分段，要求保留检查点、转录日志及终解。有效时长为迭代和采样计时之和，不拿空闲时间、续租次数或时间上限充数。`status: ok` 仅表示达到所列负载与资源要求，收敛看 `stops` 和 `study report`；不同于物理签核。

### 网格反馈、模型对照与截面诊断

`study report` 的 `grids[].metrics` 按实际尺度顺序给出序列类型和两对窗口极差。`feedback` 列出需续算的点、各目标极差上限、是否需要补充更细网格。极差过大时先减少迭代误差，再用新值重新比较；零差异不分配零容差。非单调、阶数越界、局部球形加密或证据不全时不外推。`additional_grid_required` 是补网建议，不允许自动越过已批准的网格或预算。

以下命令的路径均为原研究的控制 Run。前两条按计划冻结**新**研究；之后对新控制 Run 使用 `study propose`、逐点带外批准、`study run`、`study report`。不改变原计划、物理参数或已提交文件。

- `omp-fluent study feedback <control> --plan <json>`：例如 `{"name":"refine-error","family":0,"iterations":30,"seconds":180}`。`family` 为报告中三网格组的零基下标。每对极差之和不得超过目标差绝对值乘 `max_iteration_fraction`；各点最多分一半，取相邻约束及原阈值的最小值。只续算超限对的成员，仅支持无自动调参的单阶段冷启动父点，重载父终解而不初始化。单点不突破原迭代余量；总核秒按原计划减去已预留的执行上限，自适应研究在选定网格后只扣三套求解及全部候选划网格预算。原研究只允许一次不可变反馈分配。预算耗尽、未达标或接续步号不符均不替换为旧结果冒充通过。
- `omp-fluent study models <control> --plan <json>`：例如 `{"name":"closures","point":"base","turbulence":["sst-k-omega","k-epsilon-realizable"],"schmidt":[0.5,0.7],"max_core_seconds":3600}`。在同一合格父点原始网格上冷启动全部组合。Realizable k-ε 使用增强壁面；切换耗散方程时保留对应误差限。混合物需明确给出正的湍流 Schmidt 数序列，非混合物省略。`contrasts` 仅比较可比、合格且只改变一个因素的点，差值为后者减前者；超出两窗口极差之和不代表统计显著性。
- 模型对照要求单阶段、二阶基准，显式继承各方程格式，终解重载核对。`study report <control> --compare-control <other>` 可只读比较同项目、同父点的两个模型研究。缺证、一阶、未达门禁点列入 `excluded`，不参与差值。`status: ok` 表示有可比对，不表示实验矩阵齐全。
- `omp-fluent study diagnose <control> --plan <json>`：仅离线，例 `{"point":"coarse","compare":["medium","fine"],"outlet":"exit","species":"tracer","normal":[1,0,0],"upstream_m":[0.3,0.2,0.1],"reverse_limit":0.001,"profile_tol":0.05,"flux_tol":0.05,"jump_limit":0.05,"bins":4}`。点名和出口角色取自研究定义；二维给两个方向分量，无组分时省略 `species`。需指定平面出口外向单位法线及从远到近至少三个正距离。选等截面直段，避免切到其他支路。切面采用单元常值、顺流质量加权；二维按单位深度。回流比是反向质量流量除以正向流量，另列反向面积占比。末三截面比较归一化速度剖面、压梯、面积、组分均匀度及相对出口的通量偏差。无告警不证明出口位置无关，应以延长域对照验证。

梯度基于相邻单元面心平均位置；`jump_limit` 是质量分数跳变绝对值。网格 Péclet 用速度沿中心连线的投影和分子加湍流扩散系数计算；`Pe/2` 仅为一阶迎风等效扩散尺度，并非已使用格式的误差。出口按相同物理坐标分带，跨带面按面积分摊；贡献之和只对应目标的出口项，不能解释为局部加密的因果效应。

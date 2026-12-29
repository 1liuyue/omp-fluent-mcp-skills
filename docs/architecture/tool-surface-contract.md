# 分层 MCP 工具面契约（v4.3）

- **对外统一命名**：PyPI 包 `omp-fluent-mcp` · MCP 配置键与 CLI `omp-fluent` · MCP stdio 入口 `omp-pyfluent-mcp`。
- **三方清单单源一致**（+ 第 4 方黑盒核对）：
  1. `src/pyfluent_mcp_compat/catalog.py`（唯一手工维护的 dataclass 元数据真源）
  2. `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json`（由 `scripts/check_tool_surface.py --sync` 自动生成）
  3. `docs/architecture/tool-dependency-graph.json`（由 `scripts/check_tool_surface.py --sync` 自动生成）
  4. `python scripts/check_tool_surface.py` 用 SDK v2 客户端初始化独立 stdio 进程，核对全部名称、说明、`inputSchema` 和两项注解，对合法和非法请求同时检查 `structuredContent`、文本 JSON 和 `isError`。`--sync` 只更新派生物，不能代替黑盒检查。清单摘要变化须重新校验主机 Profile，不沿用旧锁宣称 SP0 能力已验证。

## 两条硬铁律

1. **纯注解**：`R` 为 `readOnlyHint=true`，不得写业务；`C/W/A/D` 分别是会话控制、写入、授权/裁决、清理，均为 `false`。只有 `D` 的 `destructiveHint=true`。注解描述整个工具，写工具中的预览、兼容拒绝分支不降低其风险等级。
2. **扁平参数**：31 个名称，无 `kwargs` 外壳。顶层对象不接收额外键；不得用显式 `null` 表示省略，不把字符串转数字、布尔转整数或小数转整数，拒绝非有限值。路径、标识符及必填说明不可为空白；允许空的检索文本。枚举区分大小写。嵌套固定记录也拒绝多余字段；命名数值映射、`expected_readback` 等开放键另按领域约束验证。参数不跨 action/mode 借用。省略字段才使用默认值；无关分支的默认值不要由客户端预填。

依赖图的 `depends_on` 不是每次调用必须执行的脚本。`solve_control` 与 `cfd_transaction` 的共同前提是已有 Run。预览不需要连接，`submit` 要求空闲后端，连接由认领成功的 Worker 建立。直接修改已连接求解器时才需对应会话。所有任务在机械安全护栏内默认全自主执行，无需人工激活 Grant。

`cfd_transaction(dry_run=True)` 不启动外部程序、不创建执行区间或预留。用同一请求、绑定和 `preview_sha256` 提交；`expected_readback` 只能加强必检项。依据变化或旧协议摘要未通过复核时重新预览，不能改写已绑定 Job。重放同键的已提交请求不再实施外部操作。缺少 STEP 审查依据时，只有实际建网任务才执行 CLI 的 `--prepare-cad`。

`run_status.task` 给出谱系、执行模式（`autonomous`）、`stop` 和 `budget`。`stop.state=requested` 表示停止要求落账，不表示 RPC 已退出。紧急停机通过 CLI `omp-fluent stop-task <run_dir> --scope point|study|task --reason ...` 触发；显式只读锁定通过 `omp-fluent lock-readonly <run_dir> --reason ...` 施加。`solve_control(action="interrupt")` 仅减险，不开放写权限。

`run_status.task.external_holds` 给出有关尝试的 `run_id`、`attempt_id`、操作和最后记录状态，不证明进程当下在运行。`disconnect` 的 `connected=false` 只表示已解除连接，`exited=true` 才表示具备退出依据。`external_exit_unverified` 阻止冲突的新执行，重冻或换 Worker 不解除；`task_identity_unpublished` 不允许半创建成员实算。查询不清账；外部退出核验通过 `omp-fluent reconcile-execution` 执行。

`task_stopped`、`study_stopped`、`point_stopped` 禁止自动重提；`task_usage_unproven` 不得按剩余全额计算；`lost_worker_lease` 要求停止新工作、核对原进程与事务。都不等价于等待人工批准。

## 结果投影

`command_outcome` 给出 `contract`、`met` 和 `reason_codes`；原有 `status`、Job `state`、`verdict` 等仍保留。`run_status` 读取快照，`solve_monitor` 只投影相关执行和事务摘要。`case_inspect(verify_hashes=true)` 复核当前适用证据，默认不重算大型场文件摘要。`report_build` 能生成诊断报告，不承诺图件齐全。`approve_gate` 与 `omp-fluent gate approve` 均按当前冻结快照、输入完整性、事务完整性、客观证据与 SP0 Profile 漂移严格校验 `EVIDENCE-COMPLETE` / `PASS`，证据不足一律阻断。详见[当前评价与历史决定](storage-and-saga.md)。

`case_inspect.final_integrity.verdict` 只评价已登记文件。默认 `provenance=unchecked`；完整核验时同时检查 `origin`、`controlled` 与 `assessment`。`published` 也可能是外部导入；`legacy_bound` 只表示原事务与旧回执的绑定可复核，`registration_only` 不能支撑受控执行，`invalid` 不能用于续算。`figure_audit` 只回答指定文件或清单的检查结果。`cleanup_run` 默认预览，按 `reasons` 与 `interrupted_cleanup` 解释可退役项。文件补偿和投影重建是 CLI 维护操作，不是新 MCP 权限。

## L0–L5 会话隔离与路由规则

会话标识由服务产生，不是工具参数。`set_workflow_phase` 只写该 `(session_id, run_id)` 的层和适用的记忆推荐回执。`env/frame/mesh/solve/post/deliver` 对应 0–5，`all` 是兼容调度层，不是全权 Grant。`R` 可跨层；`C` 和新建 Run 走各自前提。其余工具须在表中层或允许的 `all`；事务仍要确定正确的 mesh/solve 域。`layer_blocked` 看 `suggested_layer`；`permission_denied` 先查任务范围、停机和当前区间，不能换 Run 重试。切层不创建授权。

`mesh/solve/deliver` 指当前 Run 有效写区间中的同名动作。冻结执行依计划还需 `qualify/recover/udf` 等；提案、声明支持、模拟结果均不证明有资格。表中 † 仅保留未冻结、从未激活过 Grant 的独立离线兼容行为，不用于实算。锚点缺失或失配、权限收窄、撤销后均不能借此降级成独立写入。显式传 `run_dir` 不存在时，不能退回当前连接或另建 Run。

## 31 项调用契约

`r` 是 `run_dir`，`!` 表必填，`=` 表省略时的默认值。未标类型为字符串，`b/i/n` 分别指布尔、整数、有限数；`[]` 表数组，`{}` 表对象。下表解释业务条件、可观察结果和安全后续；机械字段以 [catalog.py](../../src/pyfluent_mcp_compat/catalog.py) 和运行时 Schema 为准。

|工具·层/注解|输入与条件|动作、结果和下一步|
|---|---|---|
|`env_probe` 0/R|`config_path, profile_lock_path`|只读受限路径下的配置有效性及锁摘要、会话、后端状态；不应用配置、不探测签出。|
|`memory_query` 0/R|`mode=l0`；可选 `r, project_dir`。`l1` 可带 `stage,query,ranking=hybrid`（或 lexical/vector）、`top_k:i≥0=5`；`l2` 要 `card_id!`；`pitfalls` 可带 `error_text,code_snippet,solver_type,turbulence,error_code,top_k:i≥0=2`；`history` 仅 `r!`|返回卡、建议或本 Run 历史；不扩大指令范围。|
|`run_status` 1/R|`r!`|层、任务、Grant、Job、事务和 summary；先看阻断/退出记录。|
|`case_inspect` 1/R|`r!, verify_hashes:b=false`|档案视图；验收前用 true 看当前来源、完整性与 full。|
|`case_discover` 1/R|`input_path!,declared_unit,data_path`|离线读取 CAD、网格或算例，返回拓扑和缺项。单位选 m/mm/in/unknown。仅 .cas.h5 可配 .dat.h5，登记配对文件哈希不证明场数据兼容。|
|`spec_compose` 1/W|`r!,input_path,declared_unit,base_spec:{},patch:{},compile:b=false`|从输入生成骨架，或用 base_spec，省略两者时续写登记的 `setup/spec-draft.json`。递归合并对象，数组整体替换。检查 `missing_facts` 和 `precheck_errors`，仅显式确认并通过预检才返回 `compiled` 摘要。不会替换冻结快照。|
|`api_discover` 1/R|`query,path,mode=solver`（或 meshing）、`capabilities:b=false,dimension:i=2/3`（当前会话，否则 3）|检索设置、规格或查主机回执。`case_graph_spec` 和 `case_graph_v4` 均返回 v4 Schema。不能传 `verified`。|
|`physics_check` 1/R|正数 `velocity_m_s!,length_m!,density_kg_m3!,viscosity_pa_s!,area_m2,target_yplus=1,speed_of_sound_m_s=343,gravity_m_s2=9.81,specific_heat_j_kg_k,thermal_conductivity_w_m_k`；`delta_density_kg_m3:n` 可有符号|给出 SI 量级；检查单位，非实测或签核。|
|`create_run` 1/W|`r!,decision!,run_id,parent_run_id,parent_checkpoint_sha256`；分支限项目 Run|建立台账与目录，不发执行权；项目拒绝沿用 `check-project` 结果。|
|`set_workflow_phase` 1/C|`r!,layer!`，取上述六层或 all|设置本会话层；检查返回层和推荐。|
|`connect` 1/C|实机会话 `r!`，`mode=solver,dimension:i` 2/3（按已有配置、源或 3）、`cores:i≥1`（已有值或 1）|实机校验冻结绑定、停机围栏、只读锁、所有者和预算。只连接本 Run；无 Run 的模拟连接不授予执行权。|
|`disconnect` 1/C|无参数|只关自有会话；实机检查退出凭据。关闭 stdio 时亦清理自有会话。|
|`geometry_audit` 2/R|`step_path!`|读 STEP 诊断；不晋级几何。|
|`udf_audit` 2/R|`source_path!`|仅对 .c/.h 计算 SHA-256，裁决 UNKNOWN。拒绝预编译库。D2 前不做 AST 审计，不授权加载。|
|`geometry_prepare` 2/W|`r!,step_path!,output_name`（默认源名加 `_ascii`）|mesh †；生成并登记副本，不能改输入。|
|`mesh_audit` 2/R|`r` 单独复核；`profile=low_re_feedback` 仅配 `r!`。另可带 `h5_path,declared_unit`（仅 HDF5，m/mm/unknown）、已注册 `profile`、数值 `min_cell_volume,min_orthogonal_quality,max_skewness,max_aspect_ratio`、`boundary_areas:{名称:正数}`|复核冻结交接或探索性诊断（指标默认 internal-steady-rans）；不落面积，不凭外报数值放行。|
|`switch_to_solver` 2/W|`r!`|mesh、已绑定会话且无 Job；以实际返回模式为准，不能证实不登记切换。|
|`cfd_transaction` 2/3/W|`r!,patch!:{},patch_scope`（mesh/solve）、`boundary_areas:{名称:正数},expected_readback:{},dry_run:b=false,simulate_crash_after_apply:b=false`（仅模拟）；实写要 `idempotency_key!,preview_sha256!`|先预览。实写按计划校验 mesh 或 solve 及附加动作，直接改求解器须有连接；状态不明查原事务，不换键重提。|
|`solve_monitor` 3/R|`r`|读取 Job、进度和诊断，已绑定连接不可混读其他 Run。|
|`solve_control` 3/W|`r!,action!`。`submit/retry` 要空闲实机后端；`pause/resume` 针对 Job；`initialize/hybrid_initialize/standard_initialize/save_reload` 返回预览；`checkpoint` 要连接；`interrupt` 仅限已有 Job 或自有连接|除减险外需 solve；入队还需实际计划动作和适用的 deliver。重试看 Job/原进程状态。预览不能冒充保存成功，检查点不是终解。|
|`recovery_diagnose` 3/R|`symptom!,r,stage_index:i≥0,current_residual:n,proposed_changes:{名称:数值},proposed_action,has_valid_checkpoint:b`|仅建议，不花次数；自动匹配冻结步骤须明确有检查点。`monitor_pending` 等所有者，`reconcile_out_of_band` 转带外核查，硬停不试算。|
|`recover_tx` 3/W|`r!,tx_id!,resolution!`（rollback-verified/mark-aborted/reconciled）、`operator!`|在确认无活跃所有者进程及活跃外部求解进程、且未施加 `read-only` 锁定后，直接对账 `pending` 或 `unknown-interrupted` 事务；急停/中断后仍可对账。|
|`field_extract` 4/R|`values!:[]`（数值或等宽非空向量行）、`sample_limit:i≥0=5`|采样行、统计全体分量，不从外部加载求解器。|
|`flux_audit` 4/R|`r!,observed_metrics:{名称:数值}`|v2/区域求解省略或 `{}` 才回放登记证据；外报值仅探索。|
|`validation_audit` 4/R|`mode!`：yplus 要 `yplus_values!:n[]`，`wall_treatment=low_re`（或 wall_function/yplus_insensitive）；gci 要数值 `phi_coarse!,phi_medium!,phi_fine!,r21!,r32!`；field_coverage 要 `planned_ids!:[]` 和 `observed_records!:[{id,simulated:n,field:n}]`|检查相应覆盖率或数值判据；命令成功不等于判据通过。|
|`figure_render` 5/W|`r!,figure_id!,backend=auto`（或 pyvista/paraview）、`template=contour_2d`（注册模板）、`preset`（冻结方案或默认 thesis-cn，另可 sci-double-col/sci-single-col/slide-16x9）|deliver †；看 `image_rendered` 与真实清单。`explore-` 只生成探索契约，不能代替计划图件。|
|`figure_audit` 5/R|`figure_path` 与 `manifest_path` 恰选一个|检查像素或清单；看 verdict 与缺项。|
|`report_build` 5/W|`r!,memory_decisions:[{stage,card_id,revision,decision,reason}]`，至多 100 条，adopted/rejected，原因 ≤180 字符|deliver †；非空决定必须有 deliver。登记报告和适用的记忆回执；补交付不重算。|
|`approve_gate` 5/A|`r!,gate_id!`（environment/inputs/solve_integrity/delivery）、`verdict!`（PASS/EVIDENCE-COMPLETE/UNKNOWN/N/A/FAIL/FAIL-ACCEPTED/BLOCKED）、`reason!`|deliver †；按冻结快照、输入完整性、事务完整性、客观证据与 SP0 Profile 漂移严格校验后签发门禁裁决，证据不足或存在 `read-only`/未决事务/停机时阻断。|
|`cleanup_run` 5/D|`r!,dry_run:b=true,keep_latest_checkpoints:i≥0=1`|预览也要满足清理前提；真删须 deliver，复核保护引用与外部占用。|
|`distill_pitfall` 5/W|`r!,title!,solver_type!,turbulence!,error_code!,symptom_pattern!,minimal_fix!,verified_result!,evidence_ref!,candidates_dir`|deliver †；只能写受限候选隔离区，不使经验自动生效。|

`patch` 是闭合的操作对象，不是任意设置路径。单项标记 `load_source/solve_spec/build_mesh/regional_setup/save_reload/register_boundary_areas` 只接收 true；`initialize` 为 hybrid/standard；`iterations` 为正整数。边界、热边界及湍流模型用 `boundary/thermal_boundary/turbulence_model`，有限数用 `velocity_m_s/mass_flow_kg_s/heat_flux_w_m2`，布尔用 `energy_enabled`。`recovery` 需要 `symptom,current_residual,proposed_changes`，可给 `proposed_action`；只能改 `urf_pressure` 或 `urf_momentum` 中一个，值在 (0,1]。允许的组合、必检回读和资格由单一编译与执行绑定判断，不能从字段存在推导操作获准。

## 规程与调用

仓库 `skills/` 是公开规程的正文来源。四个用户入口及其直接链接的 `references/*.md` 随包分发；`.agents/skills.json` 不存正文。SDK 的 Skills 扩展和普通资源接口共用同一公开文件集合，不递归暴露维护技能、备份、候选或私有叠加。`scripts/check_skills.py` 检查构建映射与公开资源。客户端是否加载规程与工具层、授权无关。

`memory_query` 只读。`set_workflow_phase` 会记录正常阶段推荐，不能为了检索而切层。L5 `report_build` 的 `memory_decisions` 只记录对应版本的明确取舍，`memory_learning` 单独返回隔离结果。`distill_pitfall` 是手工候选入口，不得冒用自动回执来源。MCP 不能晋升候选。参见[记忆范围及复核](../memory/how-to-use-memory.md)。

## 拒绝与兼容

- 先验输入错误在开会话、建 Run、改层或写事件前拒绝；按 `error_code`、`field`、`constraint` 修正参数，禁止回显敏感原值。业务条件另查 `message`、`next_step`、`reason` 或领域回执。`pending` 不能当成未知中断；`unknown-interrupted` 冻结所有写工具，直到确认无活进程后经 `recover_tx` 或 `omp-fluent recover-tx` 对账，期间仍可读、请求停止和关闭自有连接。
- 直接调用返回字典。已分发的 SDK 调用返回同义文本 JSON 和 `structuredContent`，错误、阻断、不可用或回滚用 `isError` 标记；正常取得失败的审计结论不代表传输失败。方法、工具名或协议封套不合法可由 SDK 先拒绝，不保证业务结构。Skills 是可选扩展，不改变工具集和权限。
- 使用 `python -m unittest tests.test_c_protocol tests.test_c_skills tests.test_mcp_surface_and_hardening tests.test_skill_tool_examples` 检查协议及示例。说明开销应按同一序列化口径比较字符数与 UTF-8 字节；不能当作分词器计数。

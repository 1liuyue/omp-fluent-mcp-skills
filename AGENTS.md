# AGENTS.md — Fluent MCP 与 Skills 操作规范

默认用中文沟通和记录审查结论。代码、路径、字段名、命令与枚举保留原文。

## 1. 按任务选路径

仓库开发、文档维护和离线测试无需启动 Fluent 或仿真代理。仿真任务先读 `skills/fluent-sim-flow/SKILL.md`。正式运行另读 `.omp/skills/fluent-sim-flow/SKILL.md`，下文契约与恢复指引位于其 `references/`。

| 任务 | 调度方式 |
| --- | --- |
| 只读体检、离线后处理、快速出图 | 主会话直接做，留存回执并打开结果核对 |
| 复核已有结果、争议复盘、仅审图 | 只派审查员。保留证据缺口，不重跑、不改历史运行 |
| 新算例、常规设置、续算 | 规划 → 执行 → 终审。已有同一运行的有效方案且输入、授权和预算均未变时可复用规划交接 |
| 改网格、物理模型、边界条件或有重大不确定性 | 规划 → 独立预审 → 执行 → 全新上下文终审。预审退回时先修订再审 |
| 参数研究 | 冻结共同比较口径与预算，各子算例独立选路、隔离目录、核验门禁 |

按实际副作用选路，高风险条件优先。正式交付和明确要求的跨模型复审须核实独立性。读取已有成果不授予写权限。

## 2. 三角色与五阶段契约

保留 `steps.md` 的 Frame、Baseline、Execute、Verify、Decide 五阶段和各步完成条件。主会话按 `modes.md` 冻结输入、Permission Grant、验收阈值、停止条件和迭代、墙钟、恢复预算，负责调度与签核衔接。阶段不要求逐一启动代理。

| 代理 | 职责 |
| --- | --- |
| `cfd-planner` | 合并基线核查与方案生成，给出最小可逆改动、静态校验结果和回读断言 |
| `cfd-runner` | 独占审查流程的实时会话与 Fluent 写权限，按方案执行并记录原始证据 |
| `cfd-reviewer` | 独立预审、诊断或终审。每次重新读取磁盘证据，指出问题与复验条件，不直接改方案或操作求解器 |

- 派发前读 `.omp/agents/README.md` 和对应角色文件。每次使用新上下文，只传任务约束、交接和证据。核验上游 SHA-256、允许动作与剩余预算。无法隔离时只做可完成的只读工作，说明限制。
- Fluent 写入只走 `apply_cfd_transaction`。先 `dry_run` 并核对 `preview_sha256`，原样传回执行，落实检查点、回读和失败回滚。禁止直接调用公开的 `run_code` 或用直连绕过事务。
- 方案问题退规划，授权范围内的执行或渲染问题退执行。数值异常先诊断再单变量修订。物理、几何、边界或网格问题返回 Frame。许可与资源问题按专项指引处理。预算耗尽、超授权或阻断时停止自动推进。
- 模型按 `.omp/config.yml` 分配。核对实际模型，回退后重新检查。终审与任一规划或执行模型相同、身份不明或缺少隔离时，跨模型审查保持待审。归档成功只表明交接校验通过，签核按第 3 节执行。

## 3. 数据、会话与交付边界

- **目录**　平台库只跟踪共享内容和 `projects/_template/`。本机算例放在 `projects/<slug>/`，热负荷与流量以 `project.json` 为准。源几何、网格、case/data、Workbench 工程及历史运行只读。新运行写入 `projects/<slug>/runs/<case>-<task>-<MMDD-HHmm>/`，重名时加秒。根目录 `runs/` 只留 `workspace-verification.json`、`profile-verification.json`、`README.md` 和用完即清的 `_scratch/`，由 `scripts/audit_runs.py` 巡检。
- **定位与迁移**　从项目的 `runs/INDEX.md` 定位运行，用 `list_artifacts`、`show_artifact`、`export_artifact` 访问清单内产物。历史迁移用 `scripts/migrate_run.py` 新建运行，重新核验输入、授权、签核和图件。
- **权限**　读取与后处理不授权初始化、迭代、改网格或覆盖。续算须核实配对数据和已有解，禁止重新初始化。连通性探针不加载算例、不初始化、不迭代。只关闭本次拥有的会话，禁止按进程名强杀 Fluent、Workbench 或 DPF。含口令的 `server-info` 禁入证据、报告和版本库。
- **异步操作**　客户端调用超时为 30 秒。运行中按授权的中断策略使用 `interrupt_solver`，其余时间只轮询 `session_status` 的 `operation=` 和 `state=`。收到 `operation_in_progress` 时不要重发或断开。完成后读取 `receipt=` 指向的 `receipts/*.json`。Windows 中文环境的 Fluent transcript 按 GBK 读取。
- **证据**　记录输入路径、大小、修改时间、SHA-256、版本与 profile、设置差异、运行参数、指标定义、数值、单位和输出路径。缺证保留 `UNKNOWN`，许可失败、非有限值或未加载字段不得记为零或成功。按 `gates.md` 与 `validator-map.md` 核对，冲突时以 `packages/omp-fluent-mcp/src/omp_platform/checks/evidence_checks/` 实测为准并修正文档。
- **结论**　机械校验最高为 `EVIDENCE-COMPLETE`。具名人工复核才能给出 `Physical PASS`。仅有效的 `full-delegation` 可按契约另行记录 `Delegated PASS`，绑定授权人和授权记录，仍须遵守正式交付的人工签核要求。契约、输入或证据摘要变更后重新签核。授权不含对外发布。
- **图件**　渲染、平滑和跨图色标按 `visualization.md`。出版级配图按 `skills/journal-figure/SKILL.md`。交付前完成 §9 逐面板自审，且 `python -m omp_platform.render.figure_acceptance <run_dir>` 退出码为 0，否则仅可交接。

## 4. 环境与能力路由

- 主环境用 `.venv\Scripts\python.exe` 和 `-m pip`，离线出图用 `pyvista` 与 `vtk`，不装 `ansys-fluent-visualization`。DPF 用 `.venv-dpf`，Workbench 用 `.venv-workbench`。禁止改全局 Python、Ansys 安装、手改 `site-packages` 或跨环境混用 `sys.path`。
- 默认 Ansys 2024 R2 / v242（`AWP_ROOT242`）。MCP 传 `connect_kwargs.product_version='24.2'`，PyFluent 直连用 `FluentVersion.v242`，`version=` 表示维度。健康检查用 `is_active()`。低于 PyFluent 0.43+ 所需 SP05 的安装（如 v242 SP0）写入前须校验本机 runtime profile 和 `profile-manifest.json`，详见 `execution.md` 与 `recovery.md`。
- 独立场数据读写、归约和传输按 `skills/fluent-data-offline/SKILL.md`。本机 Windows ANSYS/FlexNet 许可恢复按 `skills/ansys-license-recovery/SKILL.md`。旧版可视化桩 `scripts/pyfluent_legacy_shim.py` 只补导入路径，离线 `FileSession` 无 `session.scheme`。

| 任务场景 | 标准入口 |
| --- | --- |
| 实时求解器检查、设置修改、网格交互、迭代 | MCP `pyfluent-compat`，写操作按第 2 节交接 |
| 纯离线 SOP、网格/DPF 审计、工程核算 | MCP `omp-cfd-toolkit-mcp` 或 `pyfluent-compat` 复合入口 `cfd_preflight` / `cfd_audit_run` / `cfd_audit_figure` |
| 实时场数据与 monitor | MCP `get_field_data`、`compute_field_reduction`、`get_monitors`，原始数组不整块返回 |
| API 与设置发现 | MCP `search_api`、`settings_outline`、`set_exposure_level`、`describe_path` |
| 离线 case/data 与场数据 | MCP `inspect_saved_case`、`dpf_probe_results`，独立数据操作按 `fluent-data-offline` |
| 快照、journal、resilient、参数化研究 | MCP `case_snapshot`、`journal_control`、`resilient_control`、`describe_parametric_study` |
| 离线网格与流场渲染 | MCP `audit_mesh_h5`、`render_case_figure`，出版级拼图按 `journal-figure` |
| 实时内部平面、等值面与 Scheme 单位 | 授权范围内用自有 PyFluent 会话，见 `scripts/pyfluent_legacy_shim.py`、`scripts/viz_live_probe.py` |
| Workbench 连通性与版本状态 | MCP `workbench_status`（`.venv-workbench`） |
| 算例专用批处理与参数扫描 | `projects/<slug>/scripts/`，跨项目共享算子才放根 `scripts/` |
| 全仓自检与提交门禁 | `.venv\Scripts\python.exe scripts\check_all.py`，钩子与 CI 使用 `--group static` |

## 5. 仓库维护

- MCP 包位于 `packages/omp-fluent-mcp/`（`omp-pyfluent-mcp`），共享算子在包内 `src/omp_platform/`。`omp-fluent setup` 写用户级 `config.toml`，`omp-fluent mcp-config` 生成配置。只提交模板 `.mcp.example.json`（`mcpServers`）和 `.vscode/mcp.example.json`（`servers`），本机副本 `.mcp.json` 与 `.vscode/mcp.json` 严禁入库。
- `skills/` 是经 `.agents/skills.json` 桥接的分发版，`.omp/skills/` 保留仓库验证技能和检查脚本。工具以当次 `tools/list` 为准，预期名单 `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json` 只用 `scripts/verify_workspace.py --sync-tools` 更新。同步维护 `docs/operations/tool-dependency-graph.json`，用 `scripts/tool_graph_validator.py` 校验，文档不写死工具数量。
- 领域术语和决策先读 `GLOSSARY.md`、`docs/adr/`，见 `docs/agents/domain.md`。GitHub Issues 使用 `gh` 操作 `1liuyue/omp-fluent-mcp-skills`，见 `docs/agents/issue-tracker.md`。

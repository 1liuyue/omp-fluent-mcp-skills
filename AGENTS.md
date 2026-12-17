# AGENTS.md — Fluent MCP 与 Skills 操作规范

本文件只定义工作区的环境事实、目录硬边界与能力路由。默认中文；代码、路径、字段名保留原文。

- **Fluent 全生命周期、证据门禁、恢复与交付**：`skills/fluent-sim-flow/SKILL.md`
- **独立场数据与离线 case/data 读写、归约、传输**：`skills/fluent-data-offline/SKILL.md`
- **出版级科学/CFD 配图与投稿前审计**：`skills/journal-figure/SKILL.md`
- **本机 Windows ANSYS/FlexNet 许可恢复**：`skills/ansys-license-recovery/SKILL.md`

## 1. 架构与配置单一来源

- **平台与算例隔离（根目录零算例散落）**：仓库版本库仅跟踪 MCP 服务、Skills 技能包、共享支撑算子与项目模板 `projects/_template/`。本机具体算例资产一律隔离在本地 `projects/<project-slug>/`（含 `project.json`、`inputs/`、`scripts/`、`runs/`、`reports/`，默认被 `.gitignore` 忽略，不入公共/平台库）。不要从文件名推断热负荷或流量，以各项目的 `project.json` 为准。
- **Python 环境隔离**：
  - 主环境：`.venv\Scripts\python.exe`（装包统一用 `-m pip`，含离线出图所需的 `pyvista` + `vtk`；不装 `ansys-fluent-visualization`）。
  - 独立外设环境：DPF 用 `.venv-dpf`，Workbench 用 `.venv-workbench`。严禁改全局 Python、Ansys 安装或 `site-packages`，严禁跨环境混入 `sys.path`。
- **Ansys 版本与降级基线**：默认目标安装为 Ansys 2024 R2 / v242（`AWP_ROOT242`）。MCP 连接传 `connect_kwargs.product_version='24.2'`，PyFluent 直连用 `FluentVersion.v242`（`version=` 是维度参数而非产品版本），健康检查用 `is_active()`。对于低于 PyFluent 0.43+ 官方 SP05 要求的服务包（如 v242 SP0），须通过本地生成的 runtime profile 与 `profile-manifest.json` 校验后方可执行受控写操作；版本避坑见 `skills/fluent-sim-flow/references/execution.md` 与 `references/recovery.md`。
- **多端 MCP 与 Skill 同步机制**：
  - **MCP 服务**：独立安装包位于 `packages/omp-fluent-mcp/`（`omp-pyfluent-mcp`；工程 SOP 算子库在 `src/omp_platform/`），机器级配置由 `omp-fluent setup` 写入用户目录 `config.toml`、`omp-fluent mcp-config` 生成。可移植配置模板为 `.mcp.example.json`（OMP / Claude，键名 `mcpServers`）与 `.vscode/mcp.example.json`（VS Code，键名 `servers`）；本机副本 `.mcp.json` 与 `.vscode/mcp.json` 严禁入库。
  - **Skill 与 Subagent**：`skills/` 为可分发参考技能目录（纯 Markdown，可替换/自写，通过 `.agents/skills.json` 自动桥接至 Antigravity）；`.omp/skills/` 保留仓库内验证技能与检查脚本；`.omp/agents/cfd-*.md` 与 `.omp/config.yml` 定义五阶段多模型交替审查代理。
  - **工具面与依赖图同步**：运行时工具清单以当次 `tools/list` 为准，预期名单唯一来源为 `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json`（仅通过 `scripts/verify_workspace.py --sync-tools` 更新，不在文档写死数量），能力依赖关系同步维护于 `docs/operations/tool-dependency-graph.json`（由 `scripts/tool_graph_validator.py` 校验）。

## 2. 会话与执行硬边界

- **只读与落盘边界**：源几何、网格、case/data、Workbench 工程只读。新运行统一写入 `projects/<project-slug>/runs/<case>-<task>-<MMDD-HHmm>/`，同名同分钟冲突时使用秒级时间；根目录 `runs/` 仅保留本地覆写的 `workspace-verification.json`、`profile-verification.json`、`README.md` 与用完即清的 `runs/_scratch/`（由 `scripts/audit_runs.py` 巡检）。连通性探针不加载算例、不初始化、不迭代。
- **操作授权与会话所有权**：读取与后处理不授权初始化、迭代、改网格或覆盖；未授权物理改动先说明影响。禁按进程名强杀 Fluent / Workbench / DPF，只关闭本次拥有的会话。`server-info` 含连接口令，严禁写入证据、报告或版本库。
- **MCP 异步回执与编码**：客户端工具调用超时为 30 秒。长耗时操作进行中仅查 `session_status`（看 `operation=` 与 `state=`）；其他求解器工具（含 `disconnect`、`solver_status`、`run_code`）在运行中立即返回 `operation_in_progress` 且不排队。操作结束后完整输出落盘至 `receipt=` 指向的 `receipts/*.json`。Windows 中文环境下 Fluent transcript 为 GBK 编码，禁按 UTF-8 硬读中文进度。
- **沙箱与校验边界**：`validate_code` 仅做静态检查（运行中也保持纯静态），通过不代表调用成功或物理收敛。`run_code` 按白名单拦截 `import sys` 与本地模块（`forbidden_import`）；需 `settings` 建面或 `session.scheme` 单位时，启动自有 PyFluent 会话。旧版可视化桩 `scripts/pyfluent_legacy_shim.py` 仅补模块导入路径，离线 `FileSession` 无 `session.scheme`。

## 3. 能力路由

| 任务场景 | 标准入口 |
| --- | --- |
| 实时求解器检查、设置修改、网格交互、迭代 | MCP `pyfluent-compat`；正式写操作交由 `cfd-runner`，事务入口为 `apply_cfd_transaction` |
| 纯离线 SOP、网格/DPF 审计、工程核算 | MCP `omp-cfd-toolkit-mcp` 或 `pyfluent-compat` 复合入口 `cfd_preflight` / `cfd_audit_run` / `cfd_audit_figure` |
| 实时场数据与 monitor | MCP `get_field_data`、`compute_field_reduction`、`get_monitors`、`interrupt_solver`；原始数组不整块返回 |
| API 与设置发现 | MCP `search_api`、`settings_outline`、`set_exposure_level`、`describe_path` |
| 离线 case/data 与场数据 | MCP `inspect_saved_case`、`dpf_probe_results`；独立数据操作按 `fluent-data-offline` |
| 快照、journal、resilient、参数化研究 | MCP `case_snapshot`、`journal_control`、`resilient_control`、`describe_parametric_study` |
| 离线网格与流场渲染 | MCP `audit_mesh_h5`、`render_case_figure`；出版级拼图按 `journal-figure` |
| 实时内部平面、等值面与 Scheme 单位 | 自有 PyFluent 会话 + `scripts/pyfluent_legacy_shim.py`、`scripts/viz_live_probe.py` |
| Workbench 连通性与版本状态 | MCP `workbench_status`（`.venv-workbench`） |
| 算例专用批处理与参数扫描 | `projects/<slug>/scripts/`；跨项目共享算子才放根 `scripts/` |
| 全仓自检与提交门禁 | `.venv\Scripts\python.exe scripts\check_all.py`；钩子与 CI 使用 `--group static` |

**单会话 vs 多模型审查**：只读体检、离线后处理与单次快速出图直接单会话按 `fluent-sim-flow` 执行；正式 `fresh-solve`、`resume`、网格/物理改动或对外交付启用 `.omp/agents/cfd-*` 隔离多模型交替审查（仅 `cfd-runner` 持有 Fluent 写权限），并在 `projects/<slug>/runs/<run>/.evidence/reviews/decision_audit_trail.md` 留痕供人工签核（机械校验与多模型终审最高 `EVIDENCE-COMPLETE`，不替代具名人工 `PASS`）。

## 4. 证据与出图刚性要求

- **证据优先**：每次运行留存输入路径、大小、修改时间、SHA-256、版本/profile、设置差异、运行参数、指标定义、数值、单位与输出路径；异常保留原始错误。许可证失败、`NaN`/`Inf` 或未加载字段不得记为 `0` 或成功。
- **门禁与结论**：`gates.md` 是契约，`packages/omp-fluent-mcp/src/omp_platform/checks/evidence_checks/` 是执行者；冲突时按检查器判定并修 prose。机械校验最高 `EVIDENCE-COMPLETE`，具名人工复核后才可签认 `PASS`。详见 `skills/fluent-sim-flow/references/validator-map.md`。
- **图形交付**：渲染器区分、云图平滑、跨图色标与出版规范分别由 `fluent-sim-flow/references/visualization.md` 和 `journal-figure` 拥有。交付前必须完成 `journal-figure` §9 逐 panel 自审并使 `python -m omp_platform.render.figure_acceptance <run_dir>` exit 0；否则只能作为 handover。

## Agent skills

### Issue tracker

GitHub Issues in `1liuyue/omp-fluent-mcp-skills`; use the `gh` CLI. See `docs/agents/issue-tracker.md`.

### Domain docs

Single-context: root `GLOSSARY.md` and `docs/adr/`; read them when present. See `docs/agents/domain.md`.

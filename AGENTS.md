# AGENTS.md — Fluent MCP 与 Skills 操作规范

本文件只定义工作区的环境事实、目录硬边界与能力路由。执行五步闭环、门禁判据与异常恢复统一遵循 `.omp/skills/fluent-sim-flow/SKILL.md`；出版级配图遵循 `.omp/skills/journal-figure/SKILL.md`；本地许可恢复遵循 `.omp/skills/ansys-license-recovery/SKILL.md`。默认中文；代码、路径、字段名保留原文。

## 1. 架构与配置单一来源

- **平台与算例隔离（根目录零算例散落）**：仓库版本库仅跟踪 MCP 服务、Skills 技能包、共享支撑算子与项目模板 `projects/_template/`。本机具体算例资产一律隔离在本地 `projects/<project-slug>/`（含 `project.json`、`inputs/`、`scripts/`、`runs/`、`reports/`，默认被 `.gitignore` 忽略，不入公共/平台库）。不要从文件名推断热负荷或流量，以各项目的 `project.json` 为准。
- **Python 环境隔离**：
  - 主环境：`.venv\Scripts\python.exe`（装包统一用 `-m pip`，含离线出图所需的 `pyvista` + `vtk`；不装 `ansys-fluent-visualization`）。
  - 独立外设环境：DPF 用 `.venv-dpf`，Workbench 用 `.venv-workbench`。严禁改全局 Python、Ansys 安装或 `site-packages`，严禁跨环境混入 `sys.path`。
- **Ansys 版本与降级基线**：默认目标安装为 Ansys 2024 R2 / v242（`AWP_ROOT242`）。MCP 连接传 `connect_kwargs.product_version='24.2'`，PyFluent 直连用 `FluentVersion.v242`（`version=` 是维度参数而非产品版本），健康检查用 `is_active()`。对于低于 PyFluent 0.43+ 官方 SP05 要求的服务包（如 v242 SP0），须通过本地生成的 runtime profile 与 `profile-manifest.json` 校验后方可执行受控写操作。
- **多端 MCP 与 Skill 同步机制**：
  - **MCP 服务**：仅注册单一入口 `pyfluent-compat`（`.venv\Scripts\omp-pyfluent-mcp.exe`，源码位于 `mcp-compat/`，工程 SOP 算子库位于 `omp_platform/`）。可移植配置模板为 `.mcp.example.json`（OMP / Claude，键名 `mcpServers`）与 `.vscode/mcp.example.json`（VS Code，键名 `servers`）；本机副本 `.mcp.json` 与 `.vscode/mcp.json` 严禁入库。
  - **Skill 与 Subagent**：`.omp/skills/` 为三套技能的唯一源码目录，通过 `.agents/skills.json` 自动桥接至 Antigravity；`.omp/agents/cfd-*.md` 与 `.omp/config.yml` 定义五阶段多模型交替审查代理。
  - **工具面与依赖图同步**：运行时工具清单以当次 `tools/list` 为准，预期名单唯一来源为 `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json`（仅通过 `scripts/verify_workspace.py --sync-tools` 更新，不在文档写死数量），能力依赖关系同步维护于 `docs/operations/tool-dependency-graph.json`（由 `scripts/tool_graph_validator.py` 校验）。

## 2. 会话与执行硬边界

- **只读与落盘边界**：源几何、网格、case/data、Workbench 工程只读。新运行统一写入 `projects/<project-slug>/runs/<任务>-<UTC时间>/`；根目录 `runs/` 仅保留本地覆写的 `workspace-verification.json`、`profile-verification.json`、`README.md` 与用完即清的 `runs/_scratch/`（由 `scripts/audit_runs.py` 巡检）。连通性探针不加载算例、不初始化、不迭代。
- **操作授权与会话所有权**：读取与后处理不授权初始化、迭代、改网格或覆盖；未授权物理改动先说明影响。禁按进程名强杀 Fluent / Workbench / DPF，只关闭本次拥有的会话。`server-info` 含连接口令，严禁写入证据、报告或版本库。
- **MCP 异步回执与编码**：客户端工具调用超时为 30 秒。长耗时操作进行中仅查 `session_status`（看 `operation=` 与 `state=`）；其他求解器工具（含 `disconnect`、`solver_status`、`run_code`）在运行中立即返回 `operation_in_progress` 且不排队。操作结束后完整输出落盘至 `receipt=` 指向的 `receipts/*.json`。Windows 中文环境下 Fluent transcript 为 GBK 编码，禁按 UTF-8 硬读中文进度。
- **沙箱与校验边界**：`validate_code` 仅做静态检查（运行中也保持纯静态），通过不代表调用成功或物理收敛。`run_code` 按白名单拦截 `import sys` 与本地模块（`forbidden_import`）；需 `settings` 建面或 `session.scheme` 单位时，启动自有 PyFluent 会话。旧版可视化桩 `scripts/pyfluent_legacy_shim.py` 仅补模块导入路径，离线 `FileSession` 无 `session.scheme`。
- **v242 SP0 网格与通量避坑**：
  - 网格任务参数读回走 `task._task.Arguments`（`arguments.set_state` 会被 `validate_code` 拦截）；几何导入参数名为 `FileName`；已有工作流时带参重调工厂或切工作流类型会被拒绝；重入面网格需显式传 `OriginalZones` 与 `AppendMesh=False`（区域数以网格对象为准）；水密工作流边界层子任务需调 `InsertCompoundChildTask()` 并读回列表；`switch_to_solver()` 后若 `session_status` 呈 `session_handle=detached`，须先 `disconnect` 再重连。
  - 质量流量统一走 `compute_boundary_flux`（参数 `zones`）。v242 SP0 build 10192 传入非激活 `physics=` 会触发 `pm/boundaries` 异常，兼容层已自动剥离 `physics=` 与单相非激活 `domain=`；`compute_surface_integral` 仅作声明 `precision_disclosure` 的低精度兜底（封顶 `EVIDENCE-COMPLETE`）。
  - 离散格式或松弛因子调整须遵循单变量试验并记录前后值，残差恶化立即退回检查点。

## 3. 能力路由

| 任务场景 | 标准入口 |
| --- | --- |
| 实时求解器检查、设置修改、网格交互、迭代 | MCP `pyfluent-compat`（正式写操作交由 `cfd-runner` 执行；支持 `set_workflow_phase` 动态收敛阶段工具集与 `apply_cfd_transaction` 原子校验/检查点/自动回滚） |
| 纯离线 SOP / 网格 / DPF / 出版配图轻量服务（零 Fluent 导入） | MCP `omp-cfd-toolkit-mcp`（或 `pyfluent-compat` 复合入口 `cfd_preflight` / `cfd_audit_run` / `cfd_audit_figure`；支持持久化预热 worker 池与 `fluent://` / `cfd://` MCP Resources） |
| 实时场数据样本/归约（面/体、标量/向量） | MCP `get_field_data`、`compute_field_reduction`（有界样本与统计；原始数组不整块返回） |
| 实时 monitor 尾值与求解中断 | MCP `get_monitors`、`interrupt_solver`（monitor 读取可在求解中调用；中断不排队） |
| API 语义/通配/整词搜索 | MCP `search_api`（`ansys.fluent.core.search`；语义模式需 `nltk`） |
| 设置元数据、活动子项/命令与暴露级别 | MCP `settings_outline`、`set_exposure_level` |
| 离线已保存 `.cas.h5`/`.dat.h5` 元数据、场范围与样本（零许可） | MCP `inspect_saved_case`（FileSession 子进程） |
| 设置快照、journal、resilient checkpoint/rollback | MCP `case_snapshot`、`journal_control`、`resilient_control`（`connect_kwargs` 传 `resilient_mode` 等） |
| 网格工作流状态与 meshing→solver 切换 | MCP `meshing_status`、`switch_to_solver`（切换不可逆） |
| 参数化研究/design points 只读查看 | MCP `describe_parametric_study`（写入仍走 `run_code` + `validate_code`） |
| 离线 L0–L4b 工程 SOP 核算（标态换算、STEP 预检、物理量级、pitfalls、资源预检、残差守护、监测漂移、实测比对、`y+`、GCI、图像挑刺） | MCP `pyfluent-compat` SOP 工具组（底层包 `omp_platform/`） |
| 离线 HDF5 网格区域/单元类型/BOI 审计（零许可） | MCP `audit_mesh_h5` |
| 已保存 `.cas.h5` / `.dat.h5` 离线场统计与通量核对 | MCP `dpf_probe_results`（`.venv-dpf`） |
| 离线 3D 云图/矢量/网格/多层截面堆叠（零许可） | MCP `render_case_figure` 或 `.omp/skills/fluent-sim-flow/scripts/viz.py`（调用 `scripts/fluent_viz_worker.py`） |
| 离线 2D 出版级拼图、XY 曲线与投稿前 4-Pass 质检 | `scripts/figure_composer.py`、MCP `render_xy_plot`、`scripts/journal_figure_audit.py`（配合 `journal-figure` 技能） |
| 离线 3D CFF 多面体切片/流线/出版级渲染（零许可） | ParaView `pvpython`（`OMP_PYFLUENT_PVPYTHON`）+ `scripts/paraview_render.py` |
| 实时内部平面/等值面、Scheme 单位、`GraphicsWindow` | 自有 PyFluent 会话 + `scripts/pyfluent_legacy_shim.py`（`scripts/viz_live_probe.py`） |
| Workbench 连通性与版本状态 | MCP `workbench_status`（`.venv-workbench`） |
| 算例专用批处理与参数扫描脚本 | `projects/<slug>/scripts/`（跨项目共享算子才放根 `scripts/`） |
| 全仓结构、测试、依赖图与 MCP 握手一键自检 | `.venv\Scripts\python.exe scripts\check_all.py`（`--group static` 为 4 秒静态子集：lint、runs/ 布局、工具图、compileall） |
| 提交前静态门禁（本地钩子 / CI） | `git config core.hooksPath .githooks`；钩子与 `.github/workflows/guardrails.yml` 均跑 `scripts/check_all.py --group static` |

**单会话 vs 多模型审查**：只读体检、离线后处理与单次快速出图直接单会话按 `fluent-sim-flow` 执行；正式 `fresh-solve`、`resume`、网格/物理改动或对外交付启用 `.omp/agents/cfd-*` 隔离多模型交替审查（仅 `cfd-runner` 持有 Fluent 写权限），并在 `projects/<slug>/runs/<run>/reviews/decision_audit_trail.md` 留痕供人工签核（机械校验与多模型终审最高 `EVIDENCE-COMPLETE`，不替代具名人工 `PASS`）。

## 4. 证据与出图刚性要求

- **运行证据闭环**：每次运行至少留存输入路径与大小/修改时间/SHA-256、版本与 profile、关键设置差异、运行参数、指标定义、数值与单位、输出路径；异常保留原始错误。许可证失败、`NaN`/`Inf` 或未加载字段严禁记为 `0` 或成功。
- **渲染器区分与云图默认平滑**：必须在 `outputs.json` 的 `figures` 中区分求解器原生 `screenshot` 与宿主侧渲染器（`render_case_figure` / `figure_composer.py` / `paraview_render.py`），并逐图打开目视检查。跨图对比先用 `"range": "shared"` 或显式 `[min, max]` 冻结色标（微调可传 `manifest` 复用缓存）。所有汇报/出版云图默认启用面积加权单元→节点平滑与空间插值（PyVista `smooth=True, interpolate_before_map=True, lighting=False`；Matplotlib `tricontourf >= 128` 级），禁默认平直色块 `shading="flat"` 或未加权 `tripcolor`（仅网格诊断可显式关闭并在 `shading_mode` 注明）；定量统计始终基于原始求解器数组计算。
- **结论分级**：所有汇报结论严格只标三类：**已执行验证**、**依据文档或源码判断**、**未验证或受阻**。
- **门禁语义以检查器为准**：`references/gates.md` 是契约、`scripts/evidence_checks/` 是执行者；两者冲突时按检查器判定并修 prose。文件职责、硬不变量（证据必须存在、`PASS` 需具名 approver、`accepted_by`/`consequence` 仅限 `FAIL-ACCEPTED`、上游非正结论阻断下游、exit 0 需 `--check-inputs` 等）见 `.omp/skills/fluent-sim-flow/references/validator-map.md`。
- **图形提交需自审记录**：`journal_figure_audit` 的 `EVIDENCE-COMPLETE` 不是提交许可。交付图形前按 `journal-figure` 的 §9 清单逐 panel 目视并填写 `qa/acceptance.json`，`scripts/figure_acceptance.py <run_dir>` 必须 exit 0；缺失或未全过的清单只能作为 handover。

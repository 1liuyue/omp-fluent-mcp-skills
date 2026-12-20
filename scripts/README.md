# `scripts/` 共享脚本架构

本目录仅存放**跨项目复用的仓库治理脚本与单算例后处理算子**（单算例历史脚本已下沉至对应 `projects/<slug>/scripts/`）。原 MCP 服务、平台校验与出版出图实现已收口至独立安装包 `packages/omp-fluent-mcp/src/omp_platform/` 与 `pyfluent_mcp_compat/`，可用 `python -m omp_platform.checks.<name>` / `python -m omp_platform.render.<name>` 调用。

## 1. 工作区治理与自检（Governance）

| 脚本 | 职责 |
| --- | --- |
| `check_all.py` | 一键全量自检（技能/agent 文档 lint、runs/layout 巡检、全部单测与 `verify_workspace.py`） |
| `check_markdown_links.py` | 校验解压发布目录内 Markdown 相对链接均存在（stdlib，无额外依赖） |
| `check_agent_docs.py` | 校验 Skill 链接、图件模板/规范同步、agent 模型绑定与文档结构 |
| `verify_workspace.py` | 项目输入哈希、代理契约、profile 与 `pyfluent-compat` MCP 握手验证（`--mcp-handshake` / `--sync-tools`） |
| `audit_runs.py` | 巡检 `runs/`、`projects/*/runs/` 与顶层目录白名单（`--strict` / `layout --strict` / `clean-scratch`） |
| `project_init.py` | 从 `projects/_template/` 创建隔离的新项目目录 |
| `tool_graph_validator.py` | 校验 `docs/operations/tool-dependency-graph.json` 与 `expected-tools.json` 一致性并做工具链规划 |
| `audit_stack_paths.py` | 审计历史单算例路径引用与只读迁移门禁 |
| `live_smoke.py` | 显式启用的本机 Fluent 实测冒烟（`OMP_LIVE_FLUENT=1`，不进入 `check_all.py`） |

## 2. 可视化、出版级拼图与图注质检（Visualization & Publication）

| 脚本 | 职责 |
| --- | --- |
| `omp_platform.render.fluent_viz_worker` / `_viz_common.py`（包内） | 宿主侧 PyVista/CFF 离线抽场与平滑渲染 worker（供 MCP `render_case_figure` 与 `checks.viz` 调用） |
| `omp_platform.render.figure_composer`（包内） | 声明式 2D/混合出版级多面板拼图引擎（期刊栏宽预设、混合栅格化 PDF、零中心/对数色标） |
| `omp_platform.render.journal_figure_audit` / `omp_platform.checks.figure_qc`（包内） | 投稿前 4-Pass 图像审计（Type 42 字体、线宽、BBox 重叠、留白率、原生 DPI 裁切与色盲条带）与物理元数据质检 |
| `paraview_render.py` | 基于 `pvpython` 的 3D 体切片、流线与出版级离屏渲染 |
| `pyfluent_legacy_shim.py` / `viz_live_probe.py` | 旧版 PyFluent 可视化接口导入兼容桩与自有实时会话平面/Scheme 探测 |
| `mesh_inset_figure.py` | 网格局部放大插图（Zoomed Inset）出版级渲染组件 |
| `caption_builder.py` / `caption_qc.py` / `publish_figure_pack.py` | 中英文双语学术图注自动构建、9 条图注规则质检与出版图包导出 |

## 3. 离线 CFD 后处理与场算子（Post-Processing & CFF Operators）

| 脚本 | 职责 |
| --- | --- |
| `section_pressure.py` / `section_velocity_ops.py` | CFF 截面压力提取、截面速度统计与测线采样算子 |
| `probe_cff_pressure.py` / `probe_cff_velocity.py` | 离线 CFF 压力/速度场探针与 DPF 交叉核对 |
| `cff_pressure_geometry.py` / `cff_velocity_*.py` | CFF 几何拓扑、最小二乘梯度、涡量/Q 判据与流线算子 |
| `post_calc.py` / `comparison_error.py` | 通用后处理派生量计算与误差对比原语 |
| `mesh_gci_toolkit.py` | 三套网格 GCI（Celik 2008）计算与收敛阶评估 |
| `pitot_acoustic_surfaces.py` | 皮托管测点网格与超声波声道采样几何生成 |
| `postprocess_budget.py` / `postprocess_figures.py` | Windows 内存/Commit 限额子进程守护与批量出图封装 |

## 4. 求解诊断、恢复状态机与监控面板（Diagnostics & Dashboard）

| 脚本 | 职责 |
| --- | --- |
| `parse_transcript.py` / `omp_platform.fluent_error_locator`（包内） | Fluent GBK/UTF-8 transcript 解析与报错/发散定位 |
| `omp_platform.recovery_state_machine`（包内） / `review_to_contract.py` | 求解异常安全恢复状态机与多模型审查结论转契约 |
| `migrate_run.py` | 将历史 revision 3 run 只读迁移到新 revision 4 目录，重算输入哈希并清空旧签认 |
| `sim_dashboard_server.py` / `omp_platform.solver_event_logger`（包内） | 本地仿真实时监控面板后端（前端 `web/sim-dashboard/` 不在本仓库分发）与事件总线 |
| `omp-fluent` CLI（包内 `omp_fluent_mcp.cli`） | 统一纳管 `omp-fluent update-index`、`omp-fluent metrics-bus` 与独立渐进式记忆库 `omp-fluent memory validate\|index\|resolve\|get\|propose\|promote`（MCP 另暴露只读 `omp://memory/*` Resources） |

## 5. 新增代码放置规则

- **单项目专用脚本**：放入 `projects/<slug>/scripts/`，禁止平铺到本目录。
- **跨项目共享的工程 SOP 核心库**：放入 `packages/omp-fluent-mcp/src/omp_platform/`（通过 `pyfluent_mcp_compat/tool_registry.py` 暴露为 MCP 工具）。
- **可分发 skill 参考内容**：放入 `skills/`（纯 Markdown；编写规范见 `skills/AUTHORING.md`）。
- **MCP 子进程运行期 worker**：放入 `packages/omp-fluent-mcp/src/pyfluent_mcp_compat/_workers/`。

# PyFluent、PyFluent-MCP 与本项目工作介绍

## 0. 本文定位与证据口径

本文说明两件事：（1）PyFluent 与 PyFluent-MCP 分别是什么、如何协同；（2）本仓库（`OMP Fluent MCP & Skills 智能仿真平台`）在这两者之上做了哪些工作。

证据口径：本文依据 PyFluent 与 PyFluent-MCP 官方 stable 文档（`https://fluent.docs.pyansys.com/version/stable/`、`https://fluent-mcp.docs.pyansys.com/version/stable/`）以及本仓库的 `README.md`、`AGENTS.md`、`mcp-compat/README.md`、`.omp/skills/fluent-sim-flow/SKILL.md`、`.omp/agents/README.md`、`docs/research/ansys-fluent-ai-research.md` 与源码目录结构撰写，结论级别为**依据文档或源码判断**。本文没有启动 Fluent、没有签出许可证、也没有执行求解；运行期结论须按第 6 节的自检命令在实际机器上取得。

---

## 1. PyFluent：Ansys Fluent 的 Python 接口

### 1.1 定位与生态

PyFluent 是 Ansys PyAnsys 家族中面向 Fluent 的 Python 客户端库，pip 包名为 `ansys-fluent-core`。它提供启动/连接 Fluent、操作求解器设置、网格工作流、TUI、结果与场数据、参数化研究等能力，是 Fluent 自动化的 Python 执行层。

| 组件 | 角色 | 何时使用 / 边界 |
| --- | --- | --- |
| `ansys-fluent-core`（PyFluent） | 启动/连接 Fluent，设置、求解、网格、场数据、参数化 | 直接控制 Fluent 时的核心库 |
| `ansys-fluent-visualization` | PyVista/Matplotlib 后处理可视化 | 需要 Python 侧可视化时按需安装；Fluent 原生图形导出不依赖它 |
| `pyfluent-parametric` | 参数化研究脚本包 | 官方仍提供独立 stable 文档与仓库；core 中也有参数化入口，按所用版本的 API 选择 |
| `ansys-api-fluent` | Fluent gRPC 的 protobuf 定义与 stubs | 普通自动化不直接使用，底层协议开发才需要 |
| `ansys-dpf-core` / `ansys-dpf-post` | 已保存结果的离线后处理 | 需要脱离 Fluent 会话处理结果时使用，不控制求解器 |
| `pyworkbench` | Workbench 工程与跨模块编排 | 已有 Workbench 工程时使用，不替代 PyFluent 的直接求解器 API |

### 1.2 工作机制

PyFluent 连接到 Ansys Fluent，Fluent 侧运行 gRPC 服务端，Python 侧通过由 Fluent 版本生成的 settings API 读写求解器对象；本地启动时默认隐藏 GUI（Windows）或无 GUI（Linux），也可连接已有会话。典型路径是 `solver.settings.<path>`、场数据接口与参数化接口。

因此 pip 只安装 Python 接口，**不安装 Fluent，也不提供许可证**。真实求解仍依赖本机 Ansys 安装与合法许可（Windows 安装器通常设置 `AWP_ROOTnnn` 帮助定位安装，Linux 需显式配置安装路径）。

### 1.3 版本与兼容性（通用）

当前 stable 文档对应 PyFluent 0.45.0。官方说明：每个 PyFluent 版本支持该版本发布时 Ansys 官方支持的 Fluent 版本；PyFluent 支持 Windows、macOS 与 Linux 上的 Python 3.12–3.14，且需要已安装并获得许可的 Fluent。

- PyFluent 0.37 是最后一个支持 2024 R2 之前 Fluent 版本的发布；后续版本不再支持这些旧版本。
- **PyFluent 不支持 Fluent Pro 许可证**。
- 给定 PyFluent 版本对 `ansys-fluent-core` 与 Python 版本有配套要求；PyFluent-MCP 安装页另要求 `ansys-fluent-core` 0.27 或更高（实时会话还需本地 PyFluent 后端）。
- Fluent 服务包（SP）会影响支持基线：低于发布包声明的 SP 时，官方支持可能不适用，需要单独做兼容性评估；不能仅凭安装目录存在就判定可用。

### 1.4 基本范式与边界

```text
launch/connect → 发现路径 → 确认存在/激活/允许值 → 最小改动 → 读回
```

- 常见入口是 `launch_fluent()` 启动后台 Fluent 并开启 gRPC 服务，或用 `connect_to_fluent(server_info_file_name=...)` 连接已有会话；也可使用 `Solver.from_install()` / `Solver.from_connection()` 等会话类型入口。server-info 文件含 IP 地址、端口与口令，不应提交到版本库。
- 设置读写走 `solver.settings.<path>`，场数据走 field data 接口；参数化可用 PyFluent-Parametric 包脚本化，core 中也有根级 `parametric_studies` 入口，以所用版本的 API 为准。
- 改动前先确认设置路径与允许值、改动后读回同一路径，是把脚本自动化用于真实算例的基本安全习惯。

---

## 2. PyFluent-MCP：把 Fluent 暴露给 AI 客户端

### 2.1 MCP 与官方服务器

MCP（Model Context Protocol）是 AI 客户端（Claude Desktop、VS Code Copilot、Cursor 等）与外部工具之间的标准协议。官方仓库为 `ansys/pyfluent-mcp`，pip 包名为 `ansys-fluent-mcp`。它把 Fluent 能力封装成工具，由宿主通过标准输入输出（stdio）启动并调用。

调用链为：

```text
AI 客户端 → PyFluent-MCP（工具层）→ PyFluent → Fluent gRPC 服务 → 许可证
```

PyFluent-MCP 是确定性工具层：负责 MCP 协议、工具面与到 Fluent 的 PyFluent/gRPC 后端，不包含模型编排、模型路由、传输策略、重试、工作流推理或 agent 循环，也不替代 Fluent 求解器或许可证。应先在 case 副本上验证。

### 2.2 工具面

官方 Tools and capabilities 页面列出 25 个工具，分为 6 组（首页概览另写 22，属于页面差异）；实际可用工具以安装版本与 MCP 客户端的 `tools/list` 为准。

按用途可把工具分为：

| 分组 | 工具 | 说明 |
| --- | --- | --- |
| 连接与会话 | `connect`、`disconnect`、`session_status`、`solver_status` | 启动或连接 Fluent，检查连接与迭代状态，释放会话 |
| Schema 发现 | `find_api`、`get_help`、`get_state`、`get_targeted_context` | 搜索设置目录、读取状态与聚焦上下文 |
| 命名对象 | `list_named_objects`、`find_named_object`、`select_named_objects` | 枚举、查找与批量选择命名对象集合 |
| 执行与校验 | `run_code`、`validate_code` | AST/签名预检与在持久 REPL 中执行代码 |
| 报告与检查 | `summarize_setup`、`simulation_report`、`screenshot` | 设置摘要、仿真报告与截图 |
| 领域工具 | `mesh_quality`、`list_fields`、`compare_files`、`probe_path`、`get_active_status`、`get_allowed_values`、`describe_named_object_template`、`describe_path` | 网格质量、场清单、文件对比与路径/模板探测 |

安装 PyFluent 周边库不会自动增加 MCP 工具；官方工具面与这些库是两套独立能力。

### 2.3 已知限制与风险

- `run_code` 在沙箱化的 PyFluent 持久 REPL 命名空间中执行，**会改变真实求解器状态**；`validate_code` 只做 AST 与签名预检，不执行代码。官方建议对生成或不可信代码先校验再执行。
- `find_api` 与 `get_help` 可离线工作：基于内置设置 schema（约 62k 路径）做本地 BM25 搜索，不依赖网络服务。
- 工具大多是每次调用无状态（除实时 Fluent 连接与 `run_code` 的 REPL 命名空间）；后端可插拔，PyFluent 为内置后端。
- 低于官方支持基线的 Fluent 版本（例如较老的 SP）需要额外兼容性评估，不能把“能连接”等同于“允许写”或“结果可信”；工具数量、参数与行为随版本变化，以安装版本与 `tools/list` 为准。

---

## 3. 本项目所做工作

### 3.0 本项目的技术选型与版本基线

- 目标安装为 Ansys 2024 R2 / v242（本机 SP0），通过 `AWP_ROOT242` 定位；本机许可证端点为 FlexNet `1055@localhost`。
- 锁定 `ansys-fluent-mcp >=0.11,<0.12` 与 `ansys-fluent-core >=0.43,<0.46`，Python 3.12–3.14；MCP 连接传 `product_version='24.2'`，PyFluent 直连用 `FluentVersion.v242`（`version=` 是维度参数，不是产品版本）。
- 本机 v242 SP0 低于官方对 2024 R2 的 SP05 支持基线。未经本地 profile 校验时，官方支持级别为 `unsupported`；仅当完成发现、校验、读回与恢复闭环后，兼容伴生服务才把该线路报告为 `verified-mutations` 并允许受控写操作，官方支持级别不会因此改变。
- 当前工具面以 `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json` 为单一来源（记录 44 个工具），由 `scripts/verify_workspace.py --sync-tools` 同步，并用 `docs/operations/tool-dependency-graph.json` 约束替代边界。
- 周边能力按边界隔离：DPF 在 `.venv-dpf`，Workbench 在 `.venv-workbench`，离线可视化在主环境用 PyVista/ParaView 脚本而不是 `ansys-fluent-visualization`；这些库不会自动进入 MCP 工具面，由本项目的专用工具或独立脚本承载。

本仓库是一个**可移植的智能化仿真工具链**，不包含具体本机算例数据。具体算例隔离在本地 `projects/<project-slug>/` 下。仓库由六层组成：

```mermaid
flowchart LR
  A[AI 客户端<br/>OMP / Claude / VS Code] --> B[pyfluent-compat<br/>MCP 兼容伴生服务]
  B --> C[官方 ansys-fluent-mcp + PyFluent]
  C --> D[(Fluent v242<br/>gRPC + 许可证)]
  B --> E[omp_platform<br/>L0–L4b 离线 SOP 算子]
  B --> F[外设工具<br/>DPF / Workbench / 渲染]
  G[.omp/skills<br/>证据门禁] --> B
  H[.omp/agents<br/>多模型审查] --> B
  I[scripts<br/>治理/出图/诊断] --> E
  I --> F
```

### 3.1 `mcp-compat`：版本感知的兼容伴生服务

`mcp-compat/` 提供 `omp-pyfluent-mcp-compat` 包，注册两个入口：`omp-pyfluent-mcp`（MCP stdio 服务）与 `omp-pyfluent-compat`（离线校验 CLI）。它**不修改 Ansys 或 `site-packages` 源码**，而是在官方 `ansys-fluent-mcp` 之上做兼容与加固：

- **兼容性判定**：`compatibility_report` 在无 Fluent 环境下报告 Fluent/SP、PyFluent、MCP、units 与生成 schema 的服务包来源；支持离线探测、静态 profile 校验（`verify-profile`）与需许可证的实时闭环（`verify-profile-live`）。
- **强制 profile 门禁**：`connect` 对缺失、损坏、不完整、未签名、被篡改或与运行时不匹配的 profile 分别返回 `profile_missing`、`profile_unreadable`、`profile_configuration_error`、`profile_stale`；兼容发现阶段还会复核记录哈希后才允许写操作。
- **工具加固**：`find_api` 默认失效关闭并带进程级熔断；`list_fields` 保留上游结果并在空结果时回退到 Core 0.43+ 公共门面；`get_targeted_context` 与 `probe_path` 做逐路径隔离，单个失效路径不再中断其他路径；`validate_code` 在剥离末尾 `.set_state(...)` / `.get_state()` 后重试语义校验，并对离线 catalog 缺失的动态 NamedObject 路径做实时实例证明后才放行。
- **结构化报告工具**：`compute_surface_integral`、`compute_boundary_flux`、`compute_flux_balance` 在执行前经 `validate_code` 接缝；空报告、零行报告或缺失请求面一律返回 `result_incomplete`，绝不伪装为 `ok`；通量平衡不臆造归一化分母，未声明 `denominator` 时只返回带符号净通量。
- **v242 SP0 专项规避**：`compute_boundary_flux` 不传 `physics=`（该参数在 SP0 build 10192 触发 `pm/boundaries` 异常），单相非激活时省略 `domain`；会计入 `receipts/*.json` 测量回执。
- **独立会话与清理**：替换版 `compare_files` 顺序启动两个自有会话，每个会话都有独立清理证明；未证明清理成功时状态不可能为 `ok`。
- **外设工具化**：`dpf_probe_results`、`workbench_status` 分别在专用解释器子进程中运行，证明清理后才返回；`render_case_figure`、`render_xy_plot`、`audit_mesh_h5` 实现零许可证离线出图与网格审计。
- **行为标注治理**：工具行为提示来自公共扩展点 `pyfluent_mcp_compat.annotations`，而不是安装包的工具映射；能启动会话或写文件的工具不会被错标为只读。

### 3.2 `omp_platform`：零 Fluent 依赖的工程 SOP 算子库

通过 `sop_tools.py` 暴露为 MCP 工具，纯 Python、零 Fluent 会话依赖，覆盖 L0–L4b：

| 层次 | 工具 | 用途 |
| --- | --- | --- |
| L0 | `convert_operating_point` | 标态/实际工况换算、密度黏度、Re/Ma、多输入冲突检测 |
| L1 | `audit_step_geometry` | STEP 预检：ISO 头尾、非 ASCII 行、单位、水密性与 B-Rep 清单 |
| L2 | `physics_oracle_check`、`query_pitfalls`、`preflight_resources` | 量级物理判据、陷阱知识库、Windows RAM/Commit/磁盘资源预检 |
| L3 | `autopilot_evaluate`、`audit_monitor_out` | 求解器 transcript 残差/发散/停滞守护与 `.out` 监测漂移审计 |
| L4a | `audit_yplus_distribution`、`compute_gci_sensitivity`、`validate_vs_field` | 面积加权 `y+` 分带、三网格 GCI 与 OAT 敏感性、实测/仿真 CSV 比对 |
| L4b | `audit_figure_vision` | 渲染 PNG 与回执的对抗式视觉挑刺 |

另有网格静态契约与 transcript 诊断，可阻止 `BoundingBoxObject.SizeRelativeLength='no'` 等已知陷阱。

### 3.3 `.omp/skills`：证据门禁技能包

- **`fluent-sim-flow`**：五阶段闭环 `Frame → Baseline → Execute → Verify → Decide`。核心不变量是 `claim = value + definition + provenance + verdict + named approver`；机械校验最高只能给出 `EVIDENCE-COMPLETE`，`PASS` 还必须有具名审核人与非纯回执的检查。门禁覆盖环境、输入、基线审计、交付、资源容量、兼容性闭环、网格、初始化、收敛、守恒、壁面分辨、参考一致性、时间步无关、统计平稳、网格无关、跨运行可比与图表完整性；前提为假时记 `N/A`，前提为真而无证据时记 `UNKNOWN`。写模式（`setup`/`mesh`/`resume`/`fresh-solve`/`study`）统一交给 `cfd-runner`。
- **`journal-figure`**：Nature/Science/Elsevier/JFM/PoF/AIAA/ASME 与学位论文栏宽预设、科学色标、出版级拼图与投稿前 4-Pass 质检；要求云图默认面积加权平滑与空间插值，定量统计始终基于原始求解器数组。
- **`ansys-license-recovery`**：本机 `1055@localhost` FlexNet 许可的分类诊断、`lmreread` 恢复与带超时的真实签出探针；即使 Fluent 打印 `<Shared_Web_License_Server>` 也只恢复本地端点。

### 3.4 `.omp/agents`：多模型交替审查

五个隔离上下文的 subagent 组成 `pre-checker → generator → runner ↔ corrector → final-reviewer` 链路：

| Agent | 职责 | Fluent 写权限 |
| --- | --- | --- |
| `cfd-pre-checker` | 只读前置审查 | 无，禁 `run_code` |
| `cfd-generator` | 只读 API 发现与提案校验 | 无，仅 `validate_code` |
| `cfd-runner` | 唯一执行者 | **独占** `connect`/`run_code`/`disconnect` |
| `cfd-corrector` | 失败根因诊断与单变量修正建议 | 只读证据 |
| `cfd-final-reviewer` | 终审、图像审阅与决策留痕 | 只读证据 |

交接物落到 `reviews/`；`review_archive.py` 与 `build_report.py` 生成 `review_summary.json` 与中文 `decision_audit_trail.md`。多模型终审最高给出 `recommend-evidence-complete`，不替代具名人工 `PASS`。

### 3.5 `scripts/`：治理、出图、后处理与监控

- **治理自检**：`check_all.py`、`verify_workspace.py`、`audit_runs.py`、`project_init.py`、`tool_graph_validator.py`、`audit_stack_paths.py`。
- **出版级出图**：`fluent_viz_worker.py`、`figure_composer.py`、`figure_style.py`、`journal_figure_audit.py`、`figure_qc.py`、`paraview_render.py`、`caption_builder.py`、`caption_qc.py`、`publish_figure_pack.py`。
- **离线场算子**：截面压力/速度、CFF 探针、涡量/Q 判据/流线、误差对比、三网格 GCI、皮托管与超声声道测点几何、内存守护与批量出图。
- **诊断与监控**：GBK/UTF-8 transcript 解析、恢复状态机、审查结论转契约、本地仿真监控面板后端（前端在 `web/sim-dashboard/`）。

### 3.6 目录隔离、证据闭环与多环境

- 源几何、网格、case/data 与项目输入只读；每次运行写入 `projects/<slug>/runs/<task>-<UTC>/`，根目录 `runs/` 只保留本地覆写回执与用完即清的 `_scratch/`。
- 每次运行至少记录输入路径、大小、修改时间、SHA-256、版本与 profile、关键设置差异、运行参数、指标定义、数值与单位、输出路径；异常保留原始错误。许可证失败、`NaN`/`Inf` 或未加载字段不得记为 `0` 或成功。
- Python 环境严格隔离：主环境 `.venv`（含 PyVista/VTK，不装 `ansys-fluent-visualization`），DPF 用 `.venv-dpf`，Workbench 用 `.venv-workbench`；子进程工具通过 `OMP_PYFLUENT_DPF_PYTHON`、`OMP_PYFLUENT_WORKBENCH_PYTHON`、`OMP_PYFLUENT_PLOT_PYTHON`、`OMP_PYFLUENT_VIZ_PYTHON` 指定解释器，缺失即失效关闭，不跨环境混入 `sys.path`。
- MCP 客户端调用超时 30 秒；长耗时操作期间只查 `session_status`，其他求解器工具立即返回 `operation_in_progress` 且不排队；结果完整输出落盘到 `receipts/*.json`。`server-info` 含连接口令，严禁写入证据、报告或版本库。

---

## 4. 端到端工作方式

```text
Frame（冻结目标/授权/前提/指标/门禁）
  → Baseline（环境兼容、会话所有权、只读盘点）
  → Execute（preflight → checkpoint → 最小改动 → 读回）
  → Verify（逐门禁判定、实测一值再批量提取、逐图目视）
  → Decide（结论分级、偏差与风险、会话处置、重跑入口）
```

读操作与后处理不授权初始化、迭代、改网格或覆盖；未授权物理改动先说明影响。禁按进程名强杀 Fluent/Workbench/DPF，只关闭本次拥有的会话。

---

## 5. 结论分级

本仓库所有汇报结论严格只标三类：

1. **已执行验证**：本次实际运行并留有回执的结论。
2. **依据文档或源码判断**：如本文，基于仓库文档与源码推断，未在运行期复验。
3. **未验证或受阻**：缺少许可证、环境不满足或证据不足，明确记录未验证原因。

机械校验与多模型终审最高只能到 `EVIDENCE-COMPLETE`；`PASS` 必须有具名人工签核。

---

## 6. 自检入口

```powershell
# 一键全量自检（技能 lint、目录卫生、依赖图、单测、MCP 握手）
.venv\Scripts\python.exe scripts\check_all.py
.venv\Scripts\python.exe scripts\check_all.py --fast   # 跳过 MCP stdio 握手

# 工具清单同步与依赖图校验
.venv\Scripts\python.exe scripts\verify_workspace.py --sync-tools
.venv\Scripts\python.exe scripts\tool_graph_validator.py

# 工作区结构与 MCP 配置可移植性检查
.venv\Scripts\python.exe scripts\verify_workspace.py --structure-only --report runs\workspace-verification.json

# 离线兼容性探测与静态 profile 校验
.venv\Scripts\omp-pyfluent-compat.exe --ansys-root "<ANSYS_V242_ROOT>" --profile-manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json"
.venv\Scripts\omp-pyfluent-compat.exe verify-profile --manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json" --ansys-root "<ANSYS_V242_ROOT>" --report "runs\profile-verification.json"
```

---

## 7. 主要参考入口

- 仓库总览与安装：`README.md`、`AGENTS.md`
- 兼容层细节：`mcp-compat/README.md`、`mcp-compat/pyproject.toml`
- 技能与代理：`.omp/skills/fluent-sim-flow/SKILL.md`、`.omp/agents/README.md`
- 工具面与依赖图：`.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json`、`docs/operations/tool-dependency-graph.json`
- 选型调研：`docs/research/ansys-fluent-ai-research.md`
- 官方文档：https://fluent.docs.pyansys.com/version/stable/ 、https://fluent-mcp.docs.pyansys.com/version/stable/ ；上游仓库：https://github.com/ansys/pyfluent 、https://github.com/ansys/pyfluent-mcp

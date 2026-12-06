# OMP Fluent MCP & Skills 智能仿真平台

面向 Ansys Fluent（默认适配 2024 R2 / v242）的可复现 CFD 智能体工具链仓库，集成 **PyFluent MCP 兼容与工程 SOP 伴生服务（`mcp-compat` + `omp_platform`）**、**证据门禁技能包（`.omp/skills`）**、**五阶段多模型交替审查代理（`.omp/agents`）** 以及 **零许可离线出版级后处理/出图算子（`scripts`）**。

> 本仓库仅包含可移植的 MCP 服务、Skills 技能、共享算子与项目初始化模板（`projects/_template/`），不包含任何具体本机算例数据或主机绝对路径。

## 1. 仓库文件架构

```text
omp/
├── AGENTS.md                        # Agent 全局操作规范、硬边界与能力路由
├── README.md                        # MCP 与 Skills 安装配置及使用说明
├── .mcp.example.json                # OMP / Claude Code MCP 可移植配置模板
├── .vscode/mcp.example.json         # VS Code MCP 可移植配置模板
├── .agents/skills.json              # Antigravity 技能自动挂载桥接 -> .omp/skills
├── .omp/                            # 智能体治理核心
│   ├── config.yml                   # 多模型审查角色映射配置
│   ├── agents/                      # 5 阶段隔离审查代理（cfd-pre-checker 等）
│   ├── skills/                      # 三大核心技能包
│   │   ├── fluent-sim-flow/         # 五阶段证据门禁 CFD 仿真闭环技能与校验脚本
│   │   ├── journal-figure/          # 顶刊/学位论文出版级配图规范与 4-Pass 质检技能
│   │   └── ansys-license-recovery/  # Windows 本地 ANSYS/FlexNet 许可证诊断恢复技能
│   └── runtime/pyfluent-profiles/   # 工具清单单一来源 expected-tools.json 与 profile 模板
├── mcp-compat/                      # omp-pyfluent-mcp-compat 服务源码与单元测试
├── omp_platform/                    # 零 Fluent 依赖的 L0–L4b CFD 工程 SOP 与视觉挑刺库
├── scripts/                         # 共享支撑脚本（工作区校验、出版拼图、CFF 后处理算子、监控后端）
├── web/sim-dashboard/               # 本地仿真实时监控面板前端资源
├── docs/                            # 运行契约说明（tool-dependency-graph.json、caption-spec.md）
├── projects/_template/              # 新建本机算例项目的标准隔离模板
├── runs/README.md                   # 本地体检回执与临时缓冲区规范
└── tests/                           # 平台契约、后处理算子与出版拼图质检单元测试
```

## 2. 快速安装与多端配置指南

### 2.1 创建隔离环境并安装 `mcp-compat`

```powershell
# 1. 创建主 Python 环境（Python 3.12–3.14）并安装核心依赖与本地兼容包
python -m venv .venv
.venv\Scripts\python.exe -m pip install "ansys-fluent-mcp>=0.11,<0.12" "ansys-fluent-core>=0.43,<0.46" pyvista vtk matplotlib h5py numpy pillow pymupdf psutil
.venv\Scripts\python.exe -m pip install --no-deps -e mcp-compat

# 2. （按需）创建独立 DPF / Workbench 外设环境
python -m venv .venv-dpf
python -m venv .venv-workbench
```

### 2.2 配置多端 MCP 服务（OMP / Claude / VS Code / Antigravity）

1. 复制模板生成本机配置（已在 `.gitignore` 忽略，不会误提交）：
   ```powershell
   Copy-Item .mcp.example.json .mcp.json
   Copy-Item .vscode\mcp.example.json .vscode\mcp.json
   ```
2. 将 `.mcp.json` 与 `.vscode/mcp.json`（若在 Antigravity 使用，同步写入全局 `~/.gemini/config/mcp_config.json`）中的占位符替换为本机实际路径：
   - `<ANSYS_V242_ROOT>`：如 `D:\\Program Files\\ANSYS Inc\\v242`
   - `<PARAVIEW_PVPYTHON>`：如 `D:\\Tools\\ParaView-6.2.1\\bin\\pvpython.exe`（用于 `paraview_render.py`）
3. 若本机 Fluent 为低于官方 SP05 基线的版本（如 v242 SP0），参照 [mcp-compat/README.md](mcp-compat/README.md) 生成本地 API 树与 `profile-manifest.json`（模板见 `.omp/runtime/pyfluent-profiles/v242-sp0/profile-manifest.example.json`），并运行静态校验：
   ```powershell
   .venv\Scripts\omp-pyfluent-compat.exe verify-profile `
     --manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json" `
     --ansys-root "<ANSYS_V242_ROOT>" `
     --report "runs\profile-verification.json"
   ```

### 2.3 Skills 技能包与多代理挂载说明

| 技能 / 代理 | 路径 | 核心职责 |
| --- | --- | --- |
| `fluent-sim-flow` | `.omp/skills/fluent-sim-flow/SKILL.md` | Frame → Baseline → Execute → Verify → Decide 五步闭环、17 项物理与交付门禁、离线 `viz.py` / `figure_qc.py` / `validate_run.py` |
| `journal-figure` | `.omp/skills/journal-figure/SKILL.md` | Nature/Science/Elsevier/JFM/PoF/学位论文栏宽预设、科学色标与 4-Pass 投稿前 PDF/TIFF/色盲质检 |
| `ansys-license-recovery` | `.omp/skills/ansys-license-recovery/SKILL.md` | 本机 `1055@localhost` FlexNet 许可证分类诊断、`lmreread` 恢复与带超时的真实签出探针 |
| `cfd-*` 审查代理 | `.omp/agents/cfd-*.md` | `pre-checker → generator → runner ↔ corrector → final-reviewer` 隔离上下文多模型交替审查（仅 `cfd-runner` 持有 Fluent 写权限） |

- **OMP CLI**：自动加载 `.omp/skills/`、`.omp/agents/` 与 `.omp/config.yml`。
- **Antigravity**：通过仓库根目录 `.agents/skills.json` 自动挂载 `.omp/skills/` 下全部三套技能，零重复维护。
- **0.45 能力补充入口**：`get_field_data` / `compute_field_reduction`（场样本与归约）、`get_monitors` / `interrupt_solver`（monitor 与运行控制）、`search_api`（API 搜索）、`settings_outline` / `set_exposure_level`（设置元数据）、`inspect_saved_case`（离线 FileSession）、`case_snapshot` / `journal_control` / `resilient_control`（快照、journal、resilient）、`meshing_status` / `switch_to_solver`（网格工作流）、`describe_parametric_study`（参数化研究）。

## 3. 新建本机隔离算例流程

所有具体算例均通过模板在本地 `projects/<project-slug>/` 下创建（已自动排除在版本库外）：

```powershell
# 从模板初始化新算例目录骨架（inputs / scripts / runs / reports / project.json）
.venv\Scripts\python.exe scripts\project_init.py my-cfd-case
```

1. 将只读几何、网格或基准 `.cas.h5`/`.dat.h5` 放入 `projects/<slug>/inputs/` 并在 `project.json` 登记文件大小与 SHA-256。
2. 算例专用脚本放入 `projects/<slug>/scripts/`；每次求解或后处理独立写入 `projects/<slug>/runs/<task>-<UTC>/`。
3. 使用 `.omp/skills/fluent-sim-flow/scripts/validate_run.py` 校验运行证据闭环。

## 4. 平台自检与工具同步命令

```powershell
# 一键全量自检（技能可移植性 lint + 目录卫生审计 + 工具依赖图校验 + 全套单测 + MCP 握手）
.venv\Scripts\python.exe scripts\check_all.py
.venv\Scripts\python.exe scripts\check_all.py --fast   # 跳过 MCP stdio 握手

# 增删 MCP 工具后同步更新 expected-tools.json，并校验与 tool-dependency-graph.json 一致性
.venv\Scripts\python.exe scripts\verify_workspace.py --sync-tools
.venv\Scripts\python.exe scripts\tool_graph_validator.py

# 工作区结构与 MCP 配置可移植性检查
.venv\Scripts\python.exe scripts\verify_workspace.py --structure-only --report runs\workspace-verification.json
```

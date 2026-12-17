# OMP Fluent MCP & Skills

面向 Ansys Fluent（默认基线：2024 R2 / v242 SP0）的可复现智能体 CFD 工程平台与 MCP 工具链。本仓库提供兼容增强版 MCP 服务、工程 SOP 算子、工作流技能包与多阶段审查规范，**不包含** Ansys 安装包、许可证或具体算例数据。

> **兼容声明**：v242 SP0 低于官方 PyFluent SP05 支持基线。本仓库通过本地 runtime profile 与证据门禁控制写操作风险，不声称 Ansys 官方支持。

---

## 一、项目介绍

本项目构建在官方 [PyFluent](https://github.com/ansys/pyfluent) 与 [PyFluent-MCP](https://github.com/ansys/pyfluent-mcp) 之上，重点解决工程 CFD 智能体落地中的三类问题：

1. **低服务包受控兼容**：在低于官方支持基线的 v242 SP0 上，将「只读连接」与「受控写操作」分离，须经本地生成的 runtime profile 与 `profile-manifest.json` 校验后方可写入。
2. **证据优先与门禁治理**：拒绝将「工具返回成功」等同于「物理正确」。正式设置改动统一走 `apply_cfd_transaction`（校验 → 快照 → 执行 → 读回，失败自动回滚）；缺失证据记为 `UNKNOWN` 而非 `0`；机械校验与多模型审查最高仅签至 `EVIDENCE-COMPLETE`，最终 `PASS` 须由具名人工复核签核。
3. **零许可离线审计与出版级出图**：对已保存的网格、case/data 文件，无需启动 Fluent 即可完成网格质量体检、场数据归约、DPF 探针提取与出版级可视化出图。

### 架构总览

客户端仅注册 **`pyfluent-compat`** 作为 Fluent 主入口（不要同时注册官方 `pyfluent`，以免争抢同一会话与许可证）；纯离线审计场景可按需启用 `omp-cfd-toolkit-mcp`。

```mermaid
flowchart LR
  client["OMP / Antigravity / Claude / VS Code"]
  compat["pyfluent-compat<br/>(omp-pyfluent-mcp)"]
  toolkit["omp-cfd-toolkit-mcp<br/>(纯离线服务)"]
  upstream["官方 PyFluent-MCP + PyFluent"]
  fluent["Ansys Fluent 与许可证"]
  sop["omp_platform 工程算子"]

  client --> compat
  client --> toolkit
  compat --> upstream --> fluent
  compat --> sop
  toolkit --> sop
```

### 核心组件

| 模块 | 路径 / 入口 | 职责与边界 |
| --- | --- | --- |
| 主 MCP 服务 | `packages/omp-fluent-mcp/` (`omp-pyfluent-mcp`) | 兼容并扩展官方工具，提供通量平衡、场归约、事务回滚、工作流阶段隔离、快照、journal 与 resilient 控制 |
| 纯离线 MCP 服务 | 同一安装包 (`omp-cfd-toolkit-mcp`) | 预检、运行审计、图检、网格 H5 审计与 DPF 探针，零 Fluent 导入 |
| 工程 SOP 算子 | `packages/omp-fluent-mcp/src/omp_platform/` | 工况换算、STEP 几何体检、物理量级校核、陷阱库、资源预检、残差与 $y^+$ 审计、GCI 网格无关性、视觉图检 |
| 智能体技能包 | `skills/`（纯 Markdown，可替换/自写） | 参考实现：仿真全生命周期、离线场数据、出版级配图与本机许可恢复 |
| 多阶段审查代理 | `.omp/agents/` | 五阶段多模型交替审查链路，仅 `cfd-runner` 持有 Fluent 写权限 |
| 算例模板 | `projects/_template/` | 本地算例隔离在 `projects/<slug>/`（默认 `.gitignore` 忽略，不入版本库） |

### 内置技能（`skills/` 参考实现）

`skills/` 是可分发、可替换的参考技能包：不装任何 skill 也能使用 MCP；自写 skill 见 [skills/AUTHORING.md](skills/AUTHORING.md)。

| 技能 | 适用场景 |
| --- | --- |
| [fluent-sim-flow](skills/fluent-sim-flow/SKILL.md) | CFD 仿真全生命周期参考流程：建模冻结、基线盘点、网格/设置、稳态/瞬态求解、收敛与守恒门禁、恢复与交付 |
| [fluent-data-offline](skills/fluent-data-offline/SKILL.md) | 独立场数据与离线 case/data 读取、FieldData/SVAR 归约、快照对比与无许可后处理 |
| [journal-figure](skills/journal-figure/SKILL.md) | 期刊与学位论文级科学/CFD 配图、色标与排版规范、投稿前 4-Pass 自审 |
| [ansys-license-recovery](skills/ansys-license-recovery/SKILL.md) | 本机 Windows ANSYS/FlexNet 许可（`1055@localhost`）诊断与最小恢复 |

仓库内验证技能（`verify-pyfluent-compat`、`verify-recovery-safety`）保留在 `.omp/skills/` 供本仓库自检使用。

---

## 二、安装指南

### 环境要求

- **操作系统**：Windows 10 / 11
- **Python**：3.12 – 3.14（主环境与外设环境隔离，禁止修改全局 Python 或 Ansys 内置环境）
- **Ansys Fluent**：默认目标为 2024 R2 / v242（已验证本机参考组合：Windows 11、Python 3.12.14、Fluent v242 SP0 build 10192、`ansys-fluent-core` 0.45.0、`ansys-fluent-mcp` 0.11.0）
- **可选外设**：DPF（独立 `.venv-dpf`）、Workbench（独立 `.venv-workbench`）、ParaView（`pvpython.exe`）

> 面向新电脑 / 同门同事的完整安装流程见 [INSTALL.md](INSTALL.md)：创建独立虚拟环境 → 安装 wheel 或源码包 → `omp-fluent setup` 探测 v242 并写入用户级 `config.toml` → `doctor` 体检 → `mcp-config` 生成客户端配置。

### 1. 安装 MCP 包（源码开发或 wheel）

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".\packages\omp-fluent-mcp[figures]"
.venv\Scripts\omp-fluent.exe setup
```

### 2. 生成 MCP 客户端配置（默认 `standard` + `core`）

```powershell
.venv\Scripts\omp-fluent.exe doctor
.venv\Scripts\omp-fluent.exe mcp-config --client antigravity --out mcp-config.json
# VS Code: --client vscode --out .vscode\mcp.json
```

- 默认 `policy=standard` + `tool_profile=core`：强制 4 条安全底线（源只读、受控写入、诚实数据、会话所有权）+ 写前检查点/读回/失败回滚，不要求日常授权签认；事务回执与 `run.json` 记录真实 `policy_mode=standard`，结论保持 `unverified`。
- 日常轻量运行可直接把已存在的 `run_dir` 传给 `apply_cfd_transaction`（首次自动初始化 `.evidence`），或用 `omp-fluent init-run --run-dir <dir> --mode setup --policy-mode standard` 预建。
- 历史绕过流程的 run 用 `omp-fluent audit-legacy-run <run_dir> --write` 生成不改写原记录的 `legacy_audit.json`（`verification=unverified-observed-only`，列出不一致项）。
- 正式交付/论文终版可切到严格治理：`mcp-config --policy strict --tool-profile full`（启用完整授权、全门禁与具名签认）。
- 生成结果包含本机绝对路径与用户级 `config.toml` 引用；`.mcp.json` 与 `.vscode/mcp.json` 为本机私有配置，**禁止提交入库**。

#### Skills 接入（可选）

- **Antigravity**：本仓库已通过 [`.agents/skills.json`](.agents/skills.json) 加载 `skills/`；其他工作区可在 `~/.gemini/config/skills.json` 添加 `{"entries":[{"path":"<绝对路径>/skills"}]}`。
- **Claude Code / OMP**：将 `skills/` 下需要的子目录放入 `.claude/skills/` 或 `~/.claude/skills/`；也可以不装官方 skill，完全使用自写 skill。

```mermaid
flowchart TD
  sp{"本机 Fluent 服务包"}
  sp -->|"v242 SP0 (低于 SP05 基线)"| low["保留以下 5 个环境变量，指向本机生成的 codegen 与 manifest"]
  sp -->|"SP05 或更新版本"| high["成套删除这 5 个环境变量，直接使用安装包自带 schema"]
```

这 5 个变量必须成套配置且指向真实存在的文件，否则服务将快速失败而不会静默降级：

```text
PYFLUENT_USE_RUNTIME_PYTHON_CLASSES
PYFLUENT_CODEGEN_OUTDIR
FLUIDS_MCP_API_OBJECTS_PATH
OMP_PYFLUENT_CATALOG_VERSION
OMP_PYFLUENT_PROFILE_MANIFEST
```

仓库仅跟踪模板 [profile-manifest.example.json](.omp/runtime/pyfluent-profiles/v242-sp0/profile-manifest.example.json)；更换 Fluent 安装或 build 后需重新生成并校验本机 profile。更详细的版本锁定、外设环境与故障排查见 [packages/omp-fluent-mcp/README.md](packages/omp-fluent-mcp/README.md)。

### 3. 迁移注意事项

- **从官方 `ansys-fluent-mcp` 迁移**：保留官方依赖包，但在客户端配置中移除 `pyfluent`，仅保留 `pyfluent-compat`。
- **迁移到另一台 Windows 主机**：重新克隆并新建虚拟环境，切勿直接拷贝 `.venv*`、`.mcp.json`、生成的 codegen、`profile-manifest.json`、`server-info`、许可证信息或算例运行目录。

### 4. 安装验证（不启动 Fluent）

运行以下任一命令执行真实 MCP `initialize` 与 `tools/list` 握手检查：

```powershell
.venv\Scripts\omp-fluent.exe doctor
.venv\Scripts\python.exe scripts\verify_workspace.py --mcp-handshake
```

或运行技能内置的 `doctor` 探针：

```powershell
.venv\Scripts\python.exe .omp\skills\verify-pyfluent-compat\scripts\mcp_verify.py --feature doctor
```

运行时工具清单以当次 `tools/list` 返回结果及 [expected-tools.json](.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json) 为准。

---

## 三、使用指南

### 常见任务入口

| 任务目标 | 推荐入口 |
| --- | --- |
| 离线分析已保存的 case/data | 激活 `fluent-data-offline`；网格体检用 `audit_mesh_h5`，场范围与摘要用 `inspect_saved_case`，离线渲染用 `render_case_figure` |
| 不加载 Fluent 执行工程审计 | 使用 `omp-cfd-toolkit-mcp` 或复合工具 `cfd_preflight`、`cfd_audit_run`、`cfd_audit_figure`、DPF 探针 |
| 初始化本地隔离算例 | 运行 `.venv\Scripts\python.exe scripts\project_init.py <slug>`，原始输入放入 `projects/<slug>/inputs/` 并登记 SHA-256 |
| 实时求解、物理/网格改动与交付 | 激活 `fluent-sim-flow`，正式写操作统一经 `apply_cfd_transaction` 执行 |
| 制作论文/报告级配图 | 激活 `journal-figure`，交付前完成逐 panel 自审并通过 `python -m omp_platform.render.figure_acceptance <run_dir>` |
| 恢复本机 FlexNet 许可 | 激活 `ansys-license-recovery`（仅限本机 `1055@localhost` 恢复） |

### 标准仿真工作流与审查链

对于正式 `fresh-solve`、`resume`、网格/物理改动或对外交付任务，遵循五阶段门禁流程：

```mermaid
flowchart LR
  frame["Frame<br/>冻结目标与边界"] --> base["Baseline<br/>只读盘点与指纹"]
  base --> exec["Execute<br/>最小事务改动并读回"]
  exec --> verify["Verify<br/>收敛/守恒/证据门禁"]
  verify --> decide["Decide<br/>分级交接与人工签核"]
```

多模型隔离审查链路为：`cfd-pre-checker` → `cfd-generator` → `cfd-runner` ↔ `cfd-corrector` → `cfd-final-reviewer`。其中只有 `cfd-runner` 拥有 Fluent 写权限，终审最高仅给出 `recommend-evidence-complete`，最终 `PASS` 须由具名人工签认。只读体检、离线后处理与单次快速出图可在单会话内直接按 `fluent-sim-flow` 执行。

### 运行期关键约定

- **异步与长耗时操作**：客户端单次工具调用超时为 30 秒。求解进行中仅查询 `session_status`（`get_monitors` 与 `interrupt_solver` 支持中途调用）；其他求解器工具会立即返回 `operation_in_progress` 且不排队，完整回执落盘至 `receipts/*.json`。
- **只读与落盘隔离**：源几何、网格、case/data 与 Workbench 工程始终只读；新运行统一写入 `projects/<slug>/runs/<case>-<task>-<MMDD-HHmm>/`。
- **编码与安全红线**：Windows 中文环境下 Fluent transcript 为 GBK 编码，读取时勿按 UTF-8 硬解码。任何日志、证据、报告或提交中均**严禁**包含 `server-info`、许可证口令、`.mcp.json`、`.venv*` 或未脱敏算例数据。

### 仓库自检（面向贡献者）

```powershell
# 全仓自检
.venv\Scripts\python.exe scripts\check_all.py

# 仅运行静态检查与门禁（钩子 / CI 默认分组）
.venv\Scripts\python.exe scripts\check_all.py --group static
```

---

## 许可与延伸阅读

- **开源协议**：本仓库源码采用 [MIT License](LICENSE)。Ansys、PyFluent、PyVista、ParaView 等第三方软件遵循各自许可证，不随本仓库分发。
- **延伸文档**：
  - 环境事实与硬边界：[AGENTS.md](AGENTS.md)
  - MCP 工具契约与故障排查：[packages/omp-fluent-mcp/README.md](packages/omp-fluent-mcp/README.md)
  - 平台架构与设计理念：[docs/pyfluent-mcp-introduction.md](docs/pyfluent-mcp-introduction.md)
  - 上游官方文档：[PyFluent Docs](https://fluent.docs.pyansys.com/version/stable/) · [PyFluent-MCP Docs](https://fluent-mcp.docs.pyansys.com/version/stable/)
- **问题反馈**：请在本仓库提交 Issue，附上系统/Ansys/Python 版本、`compatibility_report` 摘要与原始报错（注意脱敏，勿粘贴 `server-info` 或许可证口令）。

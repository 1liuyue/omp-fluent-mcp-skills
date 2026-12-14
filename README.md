# OMP Fluent MCP & Skills 智能仿真平台

Ansys Fluent（本机基线：2024 R2 / v242 SP0）的可复现智能体工具链。不替代 Fluent，仓库里没有 Ansys、许可证或算例。

它在官方 [PyFluent](https://github.com/ansys/pyfluent) 与 [PyFluent-MCP](https://github.com/ansys/pyfluent-mcp) 之上补三件事：在低于官方支持基线的 SP0 上把「能连上」和「允许写」分开；规定一次运行要留下数值、定义和来源；已保存的网格和结果可以不启动 Fluent 就审计、出图。

> v242 SP0 低于 PyFluent 官方 SP05 基线。本仓库只声称按证据门控，不声称 Ansys 官方支持。

```mermaid
flowchart TD
  start["打开本仓库"] --> goal{"现在要做的事"}
  goal -->|"先判断要不要用"| what["下面两节"]
  goal -->|"已在用官方 pyfluent MCP"| move["迁移"]
  goal -->|"换一台 Windows"| move
  goal -->|"只审已保存的结果"| use["使用"]
  goal -->|"连上本机 Fluent"| setup["安装"]
```

## 这是什么

只注册 **`pyfluent-compat`** 这一条 Fluent 入口。不要同时注册官方 `pyfluent`，两者会抢同一会话和许可证。离线进程不启动 Fluent，需要时另加，不替代主入口。

```mermaid
flowchart LR
  client["OMP / Claude / VS Code"]
  compat["pyfluent-compat"]
  toolkit["omp-cfd-toolkit-mcp"]
  upstream["官方 MCP + PyFluent"]
  fluent["Fluent 与许可证"]
  sop["omp_platform"]
  client --> compat
  client --> toolkit
  compat --> upstream --> fluent
  compat --> sop
  toolkit --> sop
```

| 层 | 在仓库里 | 边界 |
| --- | --- | --- |
| 主服务 | `mcp-compat/`，命令 `omp-pyfluent-mcp` | 官方工具仍在，另加通量、场、事务回滚、阶段工具集、snapshot、journal、resilient |
| 离线服务 | 同一包的 `omp-cfd-toolkit-mcp` | 预检、审计、出图、网格、DPF。零 Fluent 导入 |
| 算子 | `omp_platform/` | 工况、STEP、量级、陷阱、资源、残差、`y+`、GCI、图检 |
| 技能 | `.omp/skills/` | 求解门禁、离线数据、出版图、本机许可证恢复 |
| 审查 | `.omp/agents/` | 正式写操作走审查链；只有 `cfd-runner` 能改求解器 |
| 算例 | `projects/<slug>/` | 本机隔离，不入库。仓库只跟踪 `projects/_template/` |

不是「工具成功 = 物理正确」。没有证据是 `UNKNOWN`，不是 0。机械校验最高 `EVIDENCE-COMPLETE`。`PASS` 还要具名人工签核，不能只看回执。monitor 尾值不是收敛，场样本不是加权积分。

## 迁移

| 从哪来 | 怎么做 |
| --- | --- |
| 官方 `ansys-fluent-mcp` | 官方包仍是依赖，但客户端删掉 `pyfluent` 条目，只留 `pyfluent-compat`，命令指向本仓库 `.venv\Scripts\omp-pyfluent-mcp.exe`。正式改设置走 `apply_cfd_transaction`（校验、快照、执行、读回，失败则回滚） |
| 另一台 Windows | 重新克隆、重建虚拟环境。不要拷 `.venv*`、`.mcp.json`、codegen、`profile-manifest.json`、`server-info`、许可证口令、别人的算例和 `runs/` |
| 对话里直接 `run_code` | 公开 `run_code` 写入口已拒绝并指向 `apply_cfd_transaction`；读和后处理走只读工具。改设置前要发现路径、确认激活、校验、执行、读回。一次运行写入 `projects/<slug>/runs/<任务>-<UTC>/` |

```mermaid
flowchart TD
  sp{"本机 Fluent"}
  sp -->|"v242 SP0"| low["保留下面五个键，指向本机生成的 codegen"]
  sp -->|"官方支持的 SP05 或更新"| high["五个键一起删掉，用安装包自带 schema"]
```

五个键成套，不要指到不存在的文件，否则服务会失败关闭，不会悄悄退回安装包 schema：

```text
PYFLUENT_USE_RUNTIME_PYTHON_CLASSES
PYFLUENT_CODEGEN_OUTDIR
FLUIDS_MCP_API_OBJECTS_PATH
OMP_PYFLUENT_CATALOG_VERSION
OMP_PYFLUENT_PROFILE_MANIFEST
```

仓库只跟踪 [profile-manifest.example.json](.omp/runtime/pyfluent-profiles/v242-sp0/profile-manifest.example.json)。换安装或换 build 后重新生成再校验。`verify-profile` 给出的 `EVIDENCE-COMPLETE` 只表示安装指纹对上，不是官方支持，也不是 `PASS`。

技能不随 pip 安装。OMP 直接读 `.omp/skills` 与 `.omp/agents`；Antigravity 用 [`.agents/skills.json`](.agents/skills.json)。

## 安装

记录过的本机组合（2026-12-06，不是新的兼容矩阵）：Windows 11、Python 3.12.14、Fluent v242 SP0 build 10192、`ansys-fluent-core` 0.45.0、`ansys-fluent-mcp` 0.11.0。声明的 Python 范围是 3.12–3.14。

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install -e .\mcp-compat
Copy-Item .mcp.example.json .mcp.json
Copy-Item .vscode\mcp.example.json .vscode\mcp.json
```

`.mcp.json` 里必改三项：`command` 改为本仓库 `omp-pyfluent-mcp.exe` 的绝对路径，`AWP_ROOT242` 改为本机 v242 安装根，`ANSYSLMD_LICENSE_FILE` 改为你的许可证服务器。没建 `.venv-dpf`、`.venv-workbench` 或没装 ParaView 时，删掉对应的 `OMP_PYFLUENT_*` 变量。这两个 json 禁止提交。

```powershell
.venv\Scripts\python.exe scripts\verify_workspace.py --mcp-handshake
```

这条只做 `initialize` 和 `tools/list`，不启动 Fluent。工具名单以当次 `tools/list` 和 [expected-tools.json](.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json) 为准，不要在文档里记死数量。

版本钉死、DPF / Workbench / ParaView、profile 校验、实时冒烟和故障码见 [mcp-compat/README.md](mcp-compat/README.md)。

## 使用

| 要做的事 | 入口 |
| --- | --- |
| 只看已保存的 case/data | `fluent-data-offline`：先 `CaseFile` / `DataFile`，再 `FileSession`，再只读 `PrePost`。网格用 `audit_mesh_h5`，场范围用 `inspect_saved_case`，图用 `render_case_figure` |
| 不把 Fluent 装进进程 | `omp-cfd-toolkit-mcp`：`cfd_preflight`、`cfd_audit_run`、`cfd_audit_figure`、出图、DPF、`cfd://` 资源 |
| 新建本机算例 | `.venv\Scripts\python.exe scripts\project_init.py <slug>`。输入放进 `inputs/` 并登记 SHA-256，不要覆盖源文件 |
| 正式求解或改物理 | 下图。写操作只交给 `cfd-runner` |

```mermaid
flowchart LR
  frame["Frame 冻结目标"] --> base["Baseline 只读盘点"]
  base --> exec["Execute 最小改动并读回"]
  exec --> verify["Verify 逐条门禁"]
  verify --> decide["Decide 分级交接"]
```

审查链是 `cfd-pre-checker` → `cfd-generator` → `cfd-runner` ↔ `cfd-corrector` → `cfd-final-reviewer`。常规 `setup` / `resume` 可以收成「只读提案一次，再由 runner 用事务执行」，写权限不变。终审最多写 `recommend-evidence-complete`。

| 技能 | 何时打开 |
| --- | --- |
| [fluent-sim-flow](.omp/skills/fluent-sim-flow/SKILL.md) | 设置、网格、求解、收敛、守恒、正式交付 |
| [fluent-data-offline](.omp/skills/fluent-data-offline/SKILL.md) | 只读数据、场与 SVAR、快照转移 |
| [journal-figure](.omp/skills/journal-figure/SKILL.md) | 期刊与学位论文的图 |
| [ansys-license-recovery](.omp/skills/ansys-license-recovery/SKILL.md) | 只恢复本机 `1055@localhost`，不改去连远程许可服务器 |
| [verify-pyfluent-compat](.omp/skills/verify-pyfluent-compat/SKILL.md) | 验证 MCP 真实启动、工具面、只读状态、兼容报告与阶段隔离 |
| [verify-recovery-safety](.omp/skills/verify-recovery-safety/SKILL.md) | 有界穷举验证恢复状态机的检查点、硬阻断、预算与残差恶化安全不变量 |

求解进行中只查 `session_status`。`get_monitors` 和 `interrupt_solver` 可以中途调用，其他求解器工具会返回 `operation_in_progress` 且不排队。Windows 中文环境下 Fluent 输出是 GBK。

分享出去的应是源码、技能、模板和你有权给的证据。不应出现 `.mcp.json`、`.venv*`、真实算例、case/data/mesh、`server-info` 或许可证口令。

## 许可与延伸阅读

代码采用 [MIT License](LICENSE)。Ansys、PyFluent、PyVista、ParaView 遵循各自许可证，不随本仓库分发。

- 概念：[docs/pyfluent-mcp-introduction.md](docs/pyfluent-mcp-introduction.md)
- 工具契约：[mcp-compat/README.md](mcp-compat/README.md)
- 操作边界：[AGENTS.md](AGENTS.md)
- 上游文档：<https://fluent.docs.pyansys.com/version/stable/> 、<https://fluent-mcp.docs.pyansys.com/version/stable/>

问题开在本仓库 Issue。附版本、`compatibility_report` 摘要和原始错误。不要粘贴 `server-info` 或许可证口令。

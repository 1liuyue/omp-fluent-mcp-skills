# OMP Fluent MCP & Skills 智能仿真平台

面向 Ansys Fluent（本机基线：2024 R2 / v242 SP0）的可复现 CFD 智能体工具链：**PyFluent MCP 兼容伴生服务**、**证据门禁 Skills 技能包**、**五阶段多模型审查代理**与**零许可离线后处理/出图算子**。

本文是交付给他人复现使用的入口文档：按“环境要求 → 安装 → 配置 → 验证 → 运行 → 排错”的顺序执行即可。仓库不包含 Ansys 安装、许可证、具体本机算例或求解结果。

> 状态说明：本机 v242 SP0 低于 PyFluent 官方 SP05 支持基线。仓库只声称“兼容层按证据门控工作”，不声称 Ansys 官方支持；所有求解结论仍须按 `fluent-sim-flow` 的证据规则判定。

---

## 1. 这是什么，不是什么

**是：**

- 一个 stdio MCP 主服务 `pyfluent-compat`（及零 Fluent 导入的轻量离线服务 `omp-cfd-toolkit-mcp`），在官方 `ansys-fluent-mcp` 之上补齐多通量/场数据/归约、monitor、运行控制、阶段动态工具集（`set_workflow_phase`）、原子事务回滚引擎（`apply_cfd_transaction`）、MCP Resources / Progress Streaming、持久化预热 worker 池、snapshot、journal、resilient、网格状态和参数化研究等能力。
- 一套可被 OMP / Claude / VS Code / Antigravity 加载的 Skills，规定 CFD 任务的五步闭环、证据门禁（含声明式 `omp_platform/data/gates.schema.json`）、多物理场/声学/FSI 分支规范、出版配图与许可证恢复流程。
- 一套零 Fluent 依赖的离线 SOP、审计、知识蒸馏、声学模态与闭环出图算子（`omp_platform/`、`scripts/`）。

**不是：**

- 不是 Ansys Fluent 的替代品，不提供 Ansys 二进制、许可证或网格/求解器。
- 不是“工具调用成功 = 物理结果正确”的保证；机械校验最高只能到 `EVIDENCE-COMPLETE`，`PASS` 需要具名人工签核。
- 不包含任何本机算例。具体算例必须在本地 `projects/<slug>/` 隔离目录中创建，并被 `.gitignore` 排除。

---

## 2. 可复现性边界

| 可以复现 | 前提 |
| --- | --- |
| MCP 服务启动、`tools/list` 握手、单元测试、Skills lint | 克隆仓库 + Python 3.12 + 安装本仓库依赖；不需要 Fluent 许可证 |
| 离线网格/结果审计、XY 图、PyVista 出图、DPF 结果读取 | 已保存的 `.msh.h5` / `.cas.h5` / `.dat.h5` 或 CSV；不需要 Fluent 会话 |
| 实时 Fluent 连接、设置、求解、monitor、snapshot、resilient | 已安装且已许可的 Ansys 2024 R2+；本机 profile 与许可证配置正确 |
| 求解数值结果逐位一致 | 需要相同 Fluent 版本/服务包、相同输入、相同并行与数值设置；本仓库不承诺跨版本逐位一致 |

**明确不随仓库分发：** Ansys 安装、许可证、`server-info`、`.mcp.json`、`.venv*`、生成的 profile 树/API 清单、具体 `projects/*` 算例、`runs/*` 运行证据、导出的 case/data。

---

## 3. 环境要求

### 3.1 已验证组合（2026-12-06）

| 组件 | 本机验证值 |
| --- | --- |
| 操作系统 | Windows 11 x64（PowerShell 命令按 Windows 编写） |
| Python | 3.12.14（仓库 `.python-version` = `3.12`；声明范围 3.12–3.14） |
| Ansys Fluent | 2024 R2 / v242，SP0，build 10192 |
| `ansys-fluent-core` | 0.45.0 |
| `ansys-fluent-mcp` | 0.11.0 |
| `ansys-units` | 0.16.0 |
| 可视化 | `pyvista` 0.46.5、`vtk` 9.5.2、`matplotlib` 3.11.2 |
| 离线审计 | `h5py` 3.16.0、`pillow` 13.0.0、`pymupdf` 2.1、`psutil` 7.2.2 |

> 其他 Python 小版本、Fluent 服务包或 Ansys 大版本可能可用，但不在本仓库的已验证范围内；先跑第 6 节验证，再决定是否允许写操作。

### 3.2 必须

- Windows 10/11 x64，PowerShell 5.1+。
- Python 3.12（推荐 3.12.14；若 `py -3.12` 不可用，用 `python -m venv`）。不要使用全局 Python 安装仓库依赖。
- Ansys Fluent 2024 R2 或更新版本；实时求解需要合法许可证。离线工具不需要 Fluent 许可证。
- 至少一个可用的 Fluent 安装根目录，供 `AWP_ROOT242` 指向。

### 3.3 可选

- **DPF 离线后处理**：`.venv-dpf`（建议使用 v242 自带的 CPython 3.10）。
- **Workbench 状态检查**：`.venv-workbench`（Python 3.12）。
- **ParaView 出版级渲染**：`pvpython`，通过 `OMP_PYFLUENT_PVPYTHON` 指向。
- 未配置的可选环境不会阻止 MCP 启动；对应工具会返回 `environment_not_configured` / `interpreter_missing`，不会伪造结果。

---

## 4. 安装（从干净克隆开始）

### 4.1 克隆与主环境

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills

py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e .\mcp-compat
```

`pip install -e .\mcp-compat` 会按 `mcp-compat/pyproject.toml` 安装 `ansys-fluent-mcp>=0.11,<0.12` 与 `ansys-fluent-core>=0.43,<0.46`。若需要固定到本机验证组合：

```powershell
.venv\Scripts\python.exe -m pip install `
  "ansys-fluent-mcp==0.11.0" `
  "ansys-fluent-core==0.45.0"
```

### 4.2 可选：离线出图与审计依赖

只需要实时 MCP 连接时，可跳过本节。需要 `render_case_figure`、`render_xy_plot`、`audit_mesh_h5`、`audit_figure_vision` 等工具时：

```powershell
.venv\Scripts\python.exe -m pip install `
  "pyvista==0.46.5" "vtk==9.5.2" "matplotlib==3.11.2" `
  "h5py==3.16.0" "pillow==13.0.0" "pymupdf==2.1" "psutil==7.2.2"
```

### 4.3 可选：DPF 环境

DPF 必须使用独立解释器，**不要**把 DPF 包装进主 `.venv`：

```powershell
$ansys = $env:AWP_ROOT242
& "$ansys\commonfiles\CPython\3_10\winx64\Release\python\python.exe" -m venv .venv-dpf
.venv-dpf\Scripts\python.exe -m pip install "ansys-dpf-core==0.12.1" "ansys-dpf-post==0.8.0"
```

若你的安装没有自带 CPython 3.10，使用独立的 Python 3.10 创建 `.venv-dpf`；DPF Server 仍必须来自 v242 安装。

### 4.4 可选：Workbench 环境

```powershell
py -3.12 -m venv .venv-workbench
.venv-workbench\Scripts\python.exe -m pip install `
  "ansys-workbench-core==0.14.0" "ansys-api-workbench==0.4.0"
```

Workbench 工具只做只读状态/工程编排，不替代 Fluent settings API；没有 Workbench 许可证时不要启用对应工具。

### 4.5 可选：ParaView

安装 ParaView 6.x，记下 `pvpython.exe` 路径，在 MCP 配置中设置 `OMP_PYFLUENT_PVPYTHON`。仅 `scripts/paraview_render.py` 使用；MCP 主服务不依赖它。

---

## 5. 配置 MCP 服务

### 5.1 生成客户端配置（不要提交）

```powershell
Copy-Item .mcp.example.json .mcp.json
Copy-Item .vscode\mcp.example.json .vscode\mcp.json
```

`.mcp.json`、`.vscode/mcp.json` 已被 `.gitignore` 忽略；它们包含本机路径/许可证地址，禁止提交。

### 5.2 必改项

编辑 `.mcp.json`（VS Code 编辑 `.vscode/mcp.json`）：

| 键 | 改为 |
| --- | --- |
| `command` | 仓库绝对路径下的 `.venv\Scripts\omp-pyfluent-mcp.exe`，例如 `D:\\work\\omp-fluent-mcp-skills\\.venv\\Scripts\\omp-pyfluent-mcp.exe` |
| `AWP_ROOT242` | 本机 v242 安装根，例如 `D:\\Program Files\\ANSYS Inc\\v242` |
| `ANSYSLMD_LICENSE_FILE` | 你的许可证服务器；本机本地许可才是 `1055@localhost`，不要照抄到其他机器 |
| `OMP_PYFLUENT_DPF_PYTHON` | 只有创建了 `.venv-dpf` 才保留；否则删除该行 |
| `OMP_PYFLUENT_WORKBENCH_PYTHON` | 只有创建了 `.venv-workbench` 才保留；否则删除该行 |
| `OMP_PYFLUENT_PVPYTHON` | 只有安装 ParaView 才保留；否则删除该行 |

如果客户端不保证从仓库根目录启动，把所有相对路径改成绝对路径，或使用客户端支持的 `cwd` 设置。MCP 服务按客户端启动进程的工作目录解析相对路径；相对路径配置在错误的 cwd 下会找不到 `.venv` 或 profile。

### 5.3 v242 SP0 的本地 profile

本仓库的 `.mcp.example.json` 默认面向 **v242 SP0 + 本地 profile**：

```text
PYFLUENT_USE_RUNTIME_PYTHON_CLASSES=1
PYFLUENT_CODEGEN_OUTDIR=.omp\runtime\pyfluent-profiles\v242-sp0
FLUIDS_MCP_API_OBJECTS_PATH=.omp\runtime\pyfluent-profiles\v242-sp0\api_tree\api_objects.json
OMP_PYFLUENT_CATALOG_VERSION=242
OMP_PYFLUENT_PROFILE_MANIFEST=.omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json
```

这些文件是**机器绑定的生成物**，被 `.gitignore` 排除，仓库只跟踪 `profile-manifest.example.json` 和 `expected-tools.json`。换一台机器或重装 Ansys 后必须重新生成/重新校验，不能直接复制旧 manifest 冒充当前安装。

有可用 profile 时：

```powershell
.venv\Scripts\omp-pyfluent-compat.exe verify-profile `
  --manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json" `
  --ansys-root "$env:AWP_ROOT242" `
  --report "runs\profile-verification.json"
```

`status: EVIDENCE-COMPLETE` 只表示安装指纹匹配；不是官方支持结论，也不是 gate `PASS`。

若你的 Fluent 是官方支持的 SP05+，可改走“无本地 profile”路径：删除上述五个 profile/codegen/catalog 键，保留 `AWP_ROOT242` 与许可证地址；此时 `find_api` 使用安装包内置 schema。不要同时保留一套指向不存在文件的 profile 变量，否则服务按设计 fail-closed。

### 5.4 工具可用性检查（不启动 Fluent）

```powershell
.venv\Scripts\python.exe -m pip check
.venv\Scripts\python.exe -c "import ansys.fluent.core, ansys.fluent.mcp, pyfluent_mcp_compat; print('imports ok')"
.venv\Scripts\python.exe scripts\verify_workspace.py --mcp-handshake
```

最后一条只执行 MCP `initialize` + `tools/list`，不调用 `connect`、不启动 Fluent、不签出许可证。输出 `PASS` 后，客户端应能看到 `pyfluent-compat` 的工具面；实际工具清单以 `tools/list` 为准。

---

## 6. 验证（按能力分层）

### 6.1 不需要 Fluent 的代码测试

```powershell
cd mcp-compat
$env:PYTHONPATH = "src"
..\.venv\Scripts\python.exe -m unittest discover -s tests
cd ..

.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\lint.py
```

预期：MCP 测试 `OK`；skill lint `status: PASS`。

### 6.2 仓库结构/工具图/全量自检

```powershell
.venv\Scripts\python.exe scripts\check_all.py --fast
.venv\Scripts\python.exe scripts\tool_graph_validator.py
```

`check_all.py --fast` 预期 `OVERALL: PASS`。它包含 `strict-profile` 检查，因此需要第 5.3 节的有效 profile 与 `AWP_ROOT242`；没有 profile 的官方支持安装会在这里失败，这是仓库的本地基线约定，不是 MCP 连接失败。增删工具后使用：

```powershell
.venv\Scripts\python.exe scripts\verify_workspace.py --sync-tools
```

### 6.3 实时 Fluent 冒烟（需要许可证）

使用官方小算例，不要用大型生产算例做首次验证：

```powershell
.venv\Scripts\python.exe -c "from ansys.fluent.core import examples as e; print(e.download_file('mixing_elbow.cas.h5','pyfluent/mixing_elbow')); print(e.download_file('mixing_elbow.dat.h5','pyfluent/mixing_elbow'))"
```

把打印出的两个路径填入环境变量，再运行：

```powershell
$env:OMP_LIVE_FLUENT = "1"
$env:OMP_LIVE_CASE = "C:\path\to\mixing_elbow.cas.h5"
$env:OMP_LIVE_DATA = "C:\path\to\mixing_elbow.dat.h5"
.venv\Scripts\python.exe scripts\live_smoke.py
```

预期末尾为 `{"total": N, "failures": []}`；脚本会连接、加载 case/data、初始化、迭代 5 次、读取设置/场/monitor、做 snapshot/journal，并断开。`live_smoke.py` 会优先读取 `.mcp.json` 的 `pyfluent-compat.env`；若没有 `.mcp.json`，则使用当前进程环境变量。

**不要**把下载的 `mixing_elbow.*` 提交；`.gitignore` 已排除 `.cas.h5` / `.dat.h5`。

### 6.4 离线能力（无许可证）

MCP 单元测试与以下工具不需要 Fluent 会话：

- `omp-cfd-toolkit-mcp`（零 Fluent 导入的轻量伴生 MCP 服务）：暴露 `cfd_preflight`、`cfd_audit_run`、`cfd_audit_figure`、`audit_mesh_h5`、`dpf_probe_results`（支持多相 `phase` 与瞬态 `time_set`）、`render_case_figure`、`render_xy_plot`、`distill_pitfall`、`compose_publication_figure` 与 `cfd://` MCP Resources。
- `audit_mesh_h5`：HDF5 网格/BOI 审计。
- `inspect_saved_case`：已保存 case/data 的表面、字段、范围与有界样本。
- `render_case_figure` / `render_xy_plot` / `compose_publication_figure`：PyVista/Matplotlib 持久化预热 worker 池出图与闭环 4-Pass/视觉自动修复排版。
- `dpf_probe_results`：独立 `.venv-dpf` 的 DPF 结果读取（支持多相选相 `phase` 与瞬态选步 `time_set`）。
- `omp_platform` 的 L0–L4b 算子：`convert_operating_point`、`audit_step_geometry`、`physics_oracle_check`（含能量/空化/辐射/组分/电化学/Tyler-Sofrin）、`query_pitfalls`、`distill_pitfall`、`preflight_resources`、`audit_monitor_out`（支持 `steady`/`transient`）、`audit_yplus_distribution`、`compute_gci_sensitivity`、`acoustics_modes`（显式窗函数 FFT+SPL 与 Tyler-Sofrin 空间模态分解）、`surrogate`（兼容 Fluent 双行表头 `export_design_table` CSV）、`audit_figure_vision` 等。

离线工具仍需真实输入文件；仓库不附带算例。没有输入时返回结构化错误，不会用 0 或空结果冒充成功。

---

## 7. MCP 客户端与 Skills

### 7.1 客户端注册

- **OMP / Claude**：使用 `.mcp.json` 的 `mcpServers` 键。
- **VS Code**：使用 `.vscode/mcp.json` 的 `servers` 键。
- **Antigravity**：仓库根 `.agents/skills.json` 把 `.omp/skills` 桥接为技能目录；MCP 配置按客户端全局配置写入。

只注册一个入口：`pyfluent-compat`。不要同时注册官方 `pyfluent` 和本服务；两者会竞争同一 Fluent 会话和许可证。

### 7.2 技能包

| 技能 | 何时使用 | 入口 |
| --- | --- | --- |
| `fluent-sim-flow` | 运行/审计 Fluent、设置、网格、求解、后处理、收敛、许可证失败、内存压力（支持 5 阶段隔离审查与 2 阶段快轨） | [SKILL.md](.omp/skills/fluent-sim-flow/SKILL.md) |
| `fluent-data-offline` | 零许可 `CaseFile`/`DataFile` 极速读取、`FieldData` vs `SolutionVariableData` (SVAR) 注入、`Reduction`、`ExpressionBuilder`、`CaseSnapshot` 与 `PrePost` 只读会话 | [SKILL.md](.omp/skills/fluent-data-offline/SKILL.md) |
| `journal-figure` | Nature/Science/Elsevier/JFM/PoF/学位论文配图、色标、4-Pass 质检 | [SKILL.md](.omp/skills/journal-figure/SKILL.md) |
| `ansys-license-recovery` | Windows 本机 FlexNet 许可证诊断与恢复 | [SKILL.md](.omp/skills/ansys-license-recovery/SKILL.md) |

OMP 会自动加载 `.omp/skills`、`.omp/agents` 和 `.omp/config.yml`。多模型审查链为 `cfd-pre-checker → cfd-generator → cfd-runner ↔ cfd-corrector → cfd-final-reviewer`；只有 `cfd-runner` 持有 Fluent 写权限。

**证据规则**：monitor 快照不等于收敛，字段样本不等于加权归约，`case_snapshot` apply 是 case 替换，resilient checkpoint 不是 gate `PASS`。所有结论必须写清数值、定义、来源和判定级别。

---

## 8. 新建本机算例并复现一次运行

所有具体算例都放在本地 `projects/<slug>/`，仓库只保留模板：

```powershell
.venv\Scripts\python.exe scripts\project_init.py my-cfd-case
```

生成：

```text
projects/my-cfd-case/
├── project.json       # 项目元数据、Fluent 版本/精度/核数、输入清单
├── inputs/            # 只读原始几何/网格/case/data
├── scripts/           # 只服务本算例的自动化
├── runs/              # 每次运行唯一子目录
└── reports/           # 审查后的交付文档
```

复现步骤：

1. 把只读输入复制到 `projects/my-cfd-case/inputs/`，在 `project.json` 的 `inputs` 中登记路径、大小、修改时间、SHA-256；不要覆盖源文件。
2. 用项目内脚本或 MCP `connect` 加载输入；先在 case 副本上验证，不要直接改生产 case。
3. 每次求解/后处理写入 `projects/my-cfd-case/runs/<任务>-<UTC>/`，保存 `run.json`、日志、receipts、图表和输出清单。
4. 用 `.omp\skills\fluent-sim-flow\scripts\validate_run.py` 校验运行证据；用 `journal-figure` 做投稿前图检。
5. 分享项目时只分享 `project.json`、脚本、输入来源说明和 `runs/` 证据；不要分享许可证、`server-info` 或不属于你的算例。

---

## 9. 工具地图（摘要）

完整工具面与边界见 [mcp-compat/README.md](mcp-compat/README.md) 和 `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json`。

| 分组 | 代表工具 |
| --- | --- |
| 连接/兼容/阶段 | `compatibility_report`、`connect`（含 `ResilientConfig` 完整参数）、`disconnect`、`session_status`（含 `ErrorState`/脱敏 `cortex_pid`）、`solver_status`、`set_workflow_phase` |
| 事务/设置/API | `apply_cfd_transaction`（校验→快照/检查点→执行→有界验证→自动回滚 + Progress Streaming）、`find_api`、`search_api`、`probe_path`、`settings_outline`、`set_exposure_level`、`get_state`、`get_targeted_context` |
| 场/监控/运行 | `list_fields`、`get_field_data`、`compute_field_reduction`（含 `volume_average`/`force`/`moment` 等）、`get_monitors`、`interrupt_solver` |
| 报告/通量 | `compute_boundary_flux`（支持 `mass_flow`/`heat_transfer`/`heat_transfer_sensible`/`radiation_heat_transfer`/`electric_current`）、`compute_surface_integral`（含 `facet_max`/`facet_min`/`facet_avg`/`integral`）、`compute_flux_balance`、`summarize_setup`、`simulation_report` |
| 会话迁移/弹性 | `case_snapshot`、`journal_control`、`resilient_control`（含 `action="journal"`/`standby_count`/`failover_active`）、`compare_files` |
| 离线/预热池 | `inspect_saved_case`、`audit_mesh_h5`、`render_case_figure`、`render_xy_plot`、`dpf_probe_results`（支持 `phase`/`time_set`）、`cfd_preflight`、`cfd_audit_run`、`cfd_audit_figure` |
| 网格/研究 | `meshing_status`（含复合子任务与 Fault-tolerant 探测）、`switch_to_solver`、`describe_parametric_study`（含 `include_inputs`/`include_outputs`） |
| MCP Resources | `fluent://session/status`、`fluent://session/monitors/tail`、`fluent://pitfalls/catalog`、`fluent://workflow/phase`、`cfd://pitfalls/catalog`、`cfd://worker-pool/stats` |
| 工程 SOP | 见 `omp_platform/`、`omp_platform/data/gates.schema.json` 与 `docs/operations/tool-dependency-graph.json` |

---

## 10. 常见问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `profile_missing` / `profile_configuration_error` | 默认模板指向未生成的 profile，或 manifest 缺字段 | 第 5.3 节生成/校验；官方支持安装删除 profile 键 |
| `ansys-root-profile-mismatch` | `AWP_ROOT242` 与 manifest 的 `source.ansys_root` 不一致 | 改成同一安装根；不要用最新目录猜测 |
| `-95` / 许可证签出失败 | FlexNet 端点/服务/授权不可用 | 用 `ansys-license-recovery` 技能；确认 `ANSYSLMD_LICENSE_FILE` 与许可证服务器 |
| `operation_in_progress` | 求解/长操作进行中调用了非状态工具 | 只轮询 `session_status`；用 `get_monitors`/`interrupt_solver` 做运行中操作 |
| `session_handle=detached` | `switch_to_solver` 后句柄未接回 | 先 `disconnect`，再重新 `connect` |
| `unknown_surface` / `unknown_field` | 名称不在当前 case 的可用列表 | 看返回的 `available_*` 与 `complete`；修正拼写或别名 |
| `monitors_unavailable` | 尚未初始化/迭代，没有 monitor 数据 | 先 `initialize` + 少量 `iterate`；不要返回 0 冒充 |
| `field_data_unavailable` | 未加载 data、字段未激活或内存不足 | 加载 data；减小 `sample_limit`；检查 1 GiB 内存下限 |
| `environment_not_configured` | DPF/Workbench/ParaView 路径未配置 | 建对应 venv 并设置 `OMP_PYFLUENT_*`；或删除该工具配置 |
| `semantic_search_unavailable` | 未安装 `nltk`/语义搜索依赖 | 用 `mode="wildcard"`；或安装 `ansys-fluent-core[search]` |
| 中文 transcript 乱码 | Windows 中文环境 Fluent 输出为 GBK | 按 GBK 解码，不要强制 UTF-8 |
| 路径含 `%` 报错 | Fluent 会把 `%` 当格式符 | 避免 `%`；`case_snapshot`/`journal_control` 会提前拒绝 |
| OOM / standby 不同步 | 大场/多核/standby 资源不足 | 先 `preflight_resources`；降核/降网格；用 `resilient_control` 的 checkpoint，不要盲目重试 |

---

## 11. 分享前检查

```powershell
git status --short
git status --ignored --short
git ls-files | Select-String -Pattern '\.(cas|dat|msh|trn|step|stp)$|^projects/|^runs/|server-info'
```

分享包中只应出现：

- `mcp-compat/`、`omp_platform/`、`.omp/skills/`、`.omp/agents/`、`scripts/`、`docs/`、测试与配置模板；
- `projects/_template/`（不是具体算例）；
- `runs/README.md`（不是运行证据）。

不应出现：`.mcp.json`、`.vscode/mcp.json`、`.venv*`、`runs/*` 实际运行目录、`projects/<slug>/` 实际算例、`.cas.h5`/`.dat.h5`/`.msh.h5`/`.trn`、`server-info`、许可证文件或口令。

---

## 12. 已知限制

- **官方支持**：v242 SP0 不在 PyFluent 官方 SP05 支持基线内；本仓库的 `verified-mutations` 只是本地证据结论，不是 Ansys 官方支持声明。
- **profile 可移植性**：生成的 codegen 树、API 清单和 `profile-manifest.json` 与安装/版本绑定，仓库不跟踪；换机后必须重新生成/校验。
- **许可证**：实时求解需要合法 Ansys 许可证；离线工具不签出 Fluent 许可证，但仍受 Ansys 软件许可条款约束。
- **数值一致性**：不同 Fluent 服务包、并行核数、编译选项和硬件可能产生不同结果；本仓库只保证输入/设置/证据可追溯，不保证逐位复现。
- **Windows 优先**：README 命令按 PowerShell 编写；Linux/macOS 需自行替换路径分隔符和激活方式，且本仓库未在那些平台做基线验证。

---

## 13. 许可证

本仓库代码采用 [MIT License](LICENSE)。第三方依赖（Ansys、PyFluent、PyVista、ParaView 等）遵循各自许可证；Ansys 软件与许可证不随本仓库分发。

## 14. 参考与联系

- PyFluent 官方文档：https://fluent.docs.pyansys.com/version/stable/
- PyFluent-MCP 官方文档：https://fluent-mcp.docs.pyansys.com/version/stable/
- 官方仓库：https://github.com/ansys/pyfluent 、https://github.com/ansys/pyfluent-mcp
- 本仓库兼容层细节：[mcp-compat/README.md](mcp-compat/README.md)
- 操作硬边界与能力路由：[AGENTS.md](AGENTS.md)
- 项目介绍与工具边界：[docs/pyfluent-mcp-introduction.md](docs/pyfluent-mcp-introduction.md)
- 维护/问题：在 GitHub 私有仓库开 Issue，附版本、`compatibility_report` 摘要、最小复现命令和原始错误；不要粘贴 `server-info` 或许可证口令。

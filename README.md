# OMP Fluent MCP & Skills 智能仿真平台

面向 Ansys Fluent（本机基线：2024 R2 / v242 SP0）的可复现 CFD 智能体工具链。它不替代 Fluent，也不随仓库分发 Ansys、许可证或算例。它在官方 [PyFluent](https://github.com/ansys/pyfluent) 与 [PyFluent-MCP](https://github.com/ansys/pyfluent-mcp) 之上补三件事：

1. **兼容伴生服务**：在低于官方支持基线的 v242 SP0 上，用本机 profile 把“能连上”和“允许写”分开。
2. **证据门禁**：一次运行要留下数值、定义、来源和判定；机械校验到不了“物理上已通过”。
3. **零许可离线算子**：已保存的网格、case/data 和出版图可以不启动 Fluent、不签许可证就审计。

按下面的图跳到对应节，不必通读。

```mermaid
flowchart TD
  start["打开本仓库"] --> goal{"现在要做的事"}
  goal -->|"先判断要不要用"| what["第 1–3 节"]
  goal -->|"已在用官方 pyfluent MCP"| fromOfficial["第 4.1 节"]
  goal -->|"换一台 Windows"| newMachine["第 4.2 节"]
  goal -->|"只审已保存的网格或结果"| offline["第 8.1 节"]
  goal -->|"连上本机 Fluent 跑起来"| live["第 5 节起"]
```

> 本机 v242 SP0 低于 PyFluent 官方 SP05 支持基线。本仓库只声称“兼容层按证据门控工作”，不声称 Ansys 官方支持。求解结论仍按 `fluent-sim-flow` 的证据规则判定。

---

## 1. 这是什么，不是什么

**是**一个可被 OMP、Claude、VS Code、Antigravity 加载的工具链：

| 层 | 在仓库里 | 做什么 |
| --- | --- | --- |
| MCP 主服务 | `mcp-compat/`，入口 `omp-pyfluent-mcp` | 注册名 `pyfluent-compat`。官方工具仍在，并加上通量、场、monitor、事务回滚、阶段工具集、snapshot、journal、resilient |
| 离线伴生服务 | 同一包的 `omp-cfd-toolkit-mcp` | 零 Fluent 导入。预检、运行审计、出图、网格审计、DPF 探针 |
| 工程算子 | `omp_platform/` | 标态换算、STEP 预检、量级物理、陷阱库、资源预检、残差守护、`y+`、GCI、图检。不启动 Fluent |
| 技能 | `.omp/skills/` | 规定五步闭环、离线数据路由、出版配图、本机许可证恢复 |
| 审查代理 | `.omp/agents/` | 正式写操作走隔离审查；只有 `cfd-runner` 能改求解器 |
| 算例 | `projects/<slug>/` | 本机隔离，默认不入库。仓库只跟踪 `projects/_template/` |

**不是：**

- 不是 Fluent 的替代品，不提供求解器二进制、许可证或网格。
- 不是“工具返回成功 = 物理结果正确”。机械校验最高是 `EVIDENCE-COMPLETE`。`PASS` 要有具名人工签核，而且不能只看回执。
- 不包含任何本机算例。具体算例放在 `projects/<slug>/`，由 `.gitignore` 排除。

```text
仓库根
├── mcp-compat/          兼容伴生服务与其测试
├── omp_platform/        零 Fluent 的 SOP 算子
├── .omp/skills/         fluent-sim-flow、fluent-data-offline、journal-figure、ansys-license-recovery
├── .omp/agents/         五角色审查链
├── scripts/             治理自检、出图、离线后处理
├── docs/                概念介绍与工具依赖图
├── projects/_template/  算例目录模板，不是算例
└── runs/README.md       运行证据约定；真实 runs/ 不入库
```

---

## 2. 调用链

客户端只应注册 **`pyfluent-compat` 这一条 Fluent 入口**。不要再同时注册官方 `pyfluent`：两者会抢同一 Fluent 会话和许可证。离线伴生服务不启动 Fluent，需要时另注册，不替代主入口。

```mermaid
flowchart LR
  client["OMP / Claude / VS Code"]
  compat["pyfluent-compat"]
  toolkit["omp-cfd-toolkit-mcp"]
  upstream["官方 ansys-fluent-mcp + PyFluent"]
  fluent["Fluent gRPC + 许可证"]
  sop["omp_platform"]
  skills["Skills 门禁"]
  agents["审查代理"]
  client --> compat
  client --> toolkit
  compat --> upstream --> fluent
  compat --> sop
  toolkit --> sop
  skills -.-> client
  agents -.-> compat
```

pip 只安装 Python 接口。真实求解仍要本机 Ansys 安装和合法许可证。`server-info` 含连接口令，禁止写入证据、报告或版本库。

四周的可选环境互不混用：DPF 用 `.venv-dpf`，Workbench 用 `.venv-workbench`，出版级 3D 用 ParaView 的 `pvpython`。没配的环境返回 `environment_not_configured` / `interpreter_missing`，不会用 0 或空结果冒充成功。主环境不安装 `ansys-fluent-visualization`；离线云图走 PyVista / ParaView。

---

## 3. 和官方栈的差别

官方 PyFluent-MCP 是确定性工具层：协议、工具面、到 Fluent 的 gRPC。它不做模型编排，也不判断一次求解能不能交付。本仓库不改 Ansys，也不改 `site-packages` 里的官方源码。

| | 官方 PyFluent-MCP | 本仓库 |
| --- | --- | --- |
| 定位 | 把 Fluent 设置 API 暴露给 AI 客户端 | 在其上加兼容门禁、证据规则和离线交付 |
| 低于 SP05 的 v242 SP0 | 官方支持不适用 | 无合法 profile 时拒绝写；校验通过后才允许受控写。官方支持级别不变 |
| 写求解器 | `validate_code` 后 `run_code` 会改真实状态 | 同样会改真实状态。正式任务还要求检查点、读回、失败回滚 |
| 已保存结果 | 不在官方工具面里 | `inspect_saved_case`、`audit_mesh_h5`、DPF、PyVista 出图，不签 Fluent 许可证 |
| 结论 | 工具成功不等于物理正确 | 结论只标三级：已执行验证 / 依据文档或源码判断 / 未验证或受阻 |

证据等级不是装饰。没有证据是 `UNKNOWN`，不是通过。

```mermaid
flowchart LR
  unk["UNKNOWN"] --> ev["EVIDENCE-COMPLETE"]
  ev --> named["PASS"]
```

- `UNKNOWN`：前提成立但没有证据，或数值不闭合。禁止记成 0 或成功。
- `EVIDENCE-COMPLETE`：数值、定义、来源都在，机械上自洽。这是脚本和多模型终审的天花板。
- `PASS`：在上一档之上，有具名审核人，而且检查不是纯回执。终审文档最多写 `recommend-evidence-complete`，不能代替这个签核。

三条容易看错的等价：monitor 尾值不是收敛；场样本不是加权积分；resilient checkpoint 不是 `PASS`。

---

## 4. 迁移

迁移分三种。三种都不要复制 `.venv`、`.mcp.json`、许可证口令或 `server-info`。

### 4.1 从官方 `ansys-fluent-mcp` 迁入

官方包仍然是依赖，只是不再作为第二个 MCP 进程启动。

1. 克隆本仓库，按第 5 节建 `.venv` 并 `pip install -e .\mcp-compat`。官方 `ansys-fluent-mcp` 会作为库装进来。
2. 客户端配置里删掉官方 `pyfluent` / `pyfluent-legacy` 条目，只留 `pyfluent-compat`，命令指向 `.venv\Scripts\omp-pyfluent-mcp.exe`。
3. 按第 4.3 节决定留不留 profile 环境变量。指到不存在的 codegen 树时，服务按设计失败关闭，不会悄悄退回安装包 schema。
4. 原有 PyFluent 脚本仍可通过 `validate_code` 再 `run_code` 执行。正式改设置时改走 `apply_cfd_transaction`：校验、快照、执行、有界验证、失败则回滚。
5. 技能和审查代理由客户端加载 `.omp/skills` 与 `.omp/agents`，不随 pip 安装。OMP 会读这些目录；其他客户端把 `.omp/skills` 指到自己的技能路径。Antigravity 用仓库根 [`.agents/skills.json`](.agents/skills.json)。
6. 跑第 7.1 节的握手。握手不调用 `connect`，不启动 Fluent。

迁完之后，官方工具（连接、`run_code`、设置发现、截图等）仍在 `tools/list` 里。新增工具的契约在 [mcp-compat/README.md](mcp-compat/README.md)。名单以 [expected-tools.json](.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json) 为准，不要在文档里记死数量。

### 4.2 换一台 Windows

| 带走 | 留下，在新机器重做 |
| --- | --- |
| `git clone` 得到的源码、技能、模板、测试 | `.venv`、`.venv-dpf`、`.venv-workbench` |
| `.mcp.example.json` 与 `.vscode/mcp.example.json` | `.mcp.json`、`.vscode/mcp.json`（本机路径和许可证地址） |
| `profile-manifest.example.json` | 已生成的 codegen 树和 `profile-manifest.json`（绑安装路径与 build） |
| 你有权分享的 `project.json`、脚本、输入来源说明 | 别人的算例、`.cas.h5` / `.dat.h5` / `.msh.h5`、`runs/` 里的证据、`server-info` |

新机器上从第 5 节做起。Ansys 安装根、许可证服务器、Fluent 服务包只要有一个不同，旧 profile 就不能拿来冒充当前安装。

### 4.3 服务包分叉：SP0 还是官方支持线

```mermaid
flowchart TD
  sp{"本机 Fluent"}
  sp -->|"v242 SP0，低于官方 SP05"| low["保留模板里的五个 profile 键"]
  sp -->|"官方支持的 SP05 或更新"| high["删掉这五个键"]
  low --> gen["对本机安装生成 codegen，写成 manifest，再 verify-profile"]
  high --> builtin["find_api 用安装包内置 schema"]
```

模板里这五个键是一套，要么一起指向**这份安装**生成的树，要么一起删除：

```text
PYFLUENT_USE_RUNTIME_PYTHON_CLASSES
PYFLUENT_CODEGEN_OUTDIR
FLUIDS_MCP_API_OBJECTS_PATH
OMP_PYFLUENT_CATALOG_VERSION
OMP_PYFLUENT_PROFILE_MANIFEST
```

仓库只跟踪 [profile-manifest.example.json](.omp/runtime/pyfluent-profiles/v242-sp0/profile-manifest.example.json)。codegen 与正式 manifest 是机器生成物，被 `.gitignore` 排除。生成物必须对应当前 `AWP_ROOT242`；校验命令在第 6.3 节。`verify-profile` 返回 `EVIDENCE-COMPLETE` 只表示安装指纹对上了，不是官方支持，也不是门禁 `PASS`。

### 4.4 从“对话里直接改求解器”迁到门禁

能调用 `run_code` 不等于可以改物理。迁到本仓库的用法是：

1. 读和后处理不授权初始化、迭代、改网格或覆盖源文件。
2. 改设置之前：发现路径、确认存在且激活、看允许值、`validate_code`、执行、读回同一路径。
3. 一次求解写进 `projects/<slug>/runs/<任务>-<UTC>/`，不覆盖上一次。
4. 正式 `fresh-solve`、`resume`、网格或物理改动：走第 8.4 节的审查链，写权限只在 `cfd-runner`。
5. 离散格式或松弛因子一次只改一个量，记下前后值；残差变坏就退回检查点。

---

## 5. 安装

从干净克隆开始。命令按 Windows PowerShell 编写。不要把依赖装进全局 Python，也不要改 Ansys 安装目录。

### 5.1 已记录的验证组合

下表是仓库记录过的本机组合（2026-12-06），不是一份新的兼容矩阵。其他 Python 小版本、Fluent 服务包或 Ansys 大版本可能能用，但不在这张表里；先做第 7 节，再决定是否允许写。

| 组件 | 记录值 |
| --- | --- |
| 操作系统 | Windows 11 x64 |
| Python | 3.12.14（`.python-version` 为 `3.12`；声明范围 3.12–3.14） |
| Ansys Fluent | 2024 R2 / v242，SP0，build 10192 |
| `ansys-fluent-core` | 0.45.0 |
| `ansys-fluent-mcp` | 0.11.0 |
| `ansys-units` | 0.16.0 |
| 可视化 | `pyvista` 0.46.5、`vtk` 9.5.2、`matplotlib` 3.11.2 |
| 离线审计 | `h5py` 3.16.0、`pillow` 13.0.0、`pymupdf` 2.1、`psutil` 7.2.2 |

必须有：Windows 10/11 x64、PowerShell 5.1+、Python 3.12、一个 Fluent 安装根（`AWP_ROOT242`）。实时求解另要合法许可证。只做离线审计时可以没有许可证。

### 5.2 主环境

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills

py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -e .\mcp-compat
```

`pip install -e .\mcp-compat` 按 `mcp-compat/pyproject.toml` 安装 `ansys-fluent-mcp>=0.11,<0.12` 与 `ansys-fluent-core>=0.43,<0.46`。要对齐上表时再钉死：

```powershell
.venv\Scripts\python.exe -m pip install `
  "ansys-fluent-mcp==0.11.0" `
  "ansys-fluent-core==0.45.0"
```

只连实时 MCP、不做离线出图时，到此即可。需要 `render_case_figure`、`render_xy_plot`、`audit_mesh_h5`、`audit_figure_vision` 时再装：

```powershell
.venv\Scripts\python.exe -m pip install `
  "pyvista==0.46.5" "vtk==9.5.2" "matplotlib==3.11.2" `
  "h5py==3.16.0" "pillow==13.0.0" "pymupdf==2.1" "psutil==7.2.2"
```

### 5.3 可选的独立环境

这些解释器不要装进主 `.venv`，也不要互相插入 `sys.path`。

```powershell
# DPF：优先用 v242 自带的 CPython 3.10。没有则用独立的 Python 3.10，DPF Server 仍必须来自 v242
$ansys = $env:AWP_ROOT242
& "$ansys\commonfiles\CPython\3_10\winx64\Release\python\python.exe" -m venv .venv-dpf
.venv-dpf\Scripts\python.exe -m pip install "ansys-dpf-core==0.12.1" "ansys-dpf-post==0.8.0"

# Workbench：只读状态，不替代 Fluent settings API
py -3.12 -m venv .venv-workbench
.venv-workbench\Scripts\python.exe -m pip install `
  "ansys-workbench-core==0.14.0" "ansys-api-workbench==0.4.0"
```

ParaView 6.x 只被 `scripts/paraview_render.py` 使用。装好后把 `pvpython.exe` 填进 `OMP_PYFLUENT_PVPYTHON`。没装就删掉该变量。

---

## 6. 接到客户端

### 6.1 生成本机配置

```powershell
Copy-Item .mcp.example.json .mcp.json
Copy-Item .vscode\mcp.example.json .vscode\mcp.json
```

这两个文件已被忽略。它们含本机路径，禁止提交。OMP / Claude 用 `.mcp.json` 的 `mcpServers`；VS Code 用 `.vscode/mcp.json` 的 `servers`。

### 6.2 必改项

| 键 | 改成 |
| --- | --- |
| `command` | 本仓库的 `.venv\Scripts\omp-pyfluent-mcp.exe` 绝对路径 |
| `AWP_ROOT242` | 本机 v242 安装根，例如 `D:\\Program Files\\ANSYS Inc\\v242` |
| `ANSYSLMD_LICENSE_FILE` | 你的许可证服务器。模板不预设别人的端点 |
| `OMP_PYFLUENT_DPF_PYTHON` | 只有建了 `.venv-dpf` 才留 |
| `OMP_PYFLUENT_WORKBENCH_PYTHON` | 只有建了 `.venv-workbench` 才留 |
| `OMP_PYFLUENT_PVPYTHON` | 只有装了 ParaView 才留 |

客户端若不从仓库根启动，相对路径会找不到 `.venv` 或 profile。把命令和环境变量里的路径改成绝对路径，或设置客户端的 `cwd`。

### 6.3 校验 SP0 profile

profile 已经在这台机器上生成、且 `AWP_ROOT242` 与 manifest 里的安装根一致时：

```powershell
.venv\Scripts\omp-pyfluent-compat.exe verify-profile `
  --manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json" `
  --ansys-root "$env:AWP_ROOT242" `
  --report "runs\profile-verification.json"
```

换过安装或 build 之后要重新生成 codegen 和 manifest，再跑这条命令。不要把另一台机器的 manifest 拷过来。

有许可证、且要用小网格做受控写闭环时，用官方小网格而不是生产算例：

```powershell
.venv\Scripts\omp-pyfluent-compat.exe verify-profile-live `
  --mesh "<official-small-mesh.msh.h5>" `
  --run-dir "projects/<slug>/runs/profile-live-<UTC>" `
  --iterations 5 `
  --report "projects/<slug>/runs/profile-live-<UTC>/report.json"
```

这里的 `EVIDENCE-COMPLETE` 表示读回与恢复对上了，仍然不是门禁 `PASS`。

---

## 7. 验证

验证按需分层。没做的那一层不要写成已通过。

### 7.1 不启动 Fluent

```powershell
.venv\Scripts\python.exe -m pip check
.venv\Scripts\python.exe -c "import ansys.fluent.core, ansys.fluent.mcp, pyfluent_mcp_compat; print('imports ok')"
.venv\Scripts\python.exe scripts\verify_workspace.py --mcp-handshake
```

最后一条只做 MCP `initialize` + `tools/list`。输出 `PASS` 后，客户端应能看到 `pyfluent-compat`。实际名单以当次 `tools/list` 为准。

```powershell
cd mcp-compat
$env:PYTHONPATH = "src"
..\.venv\Scripts\python.exe -m unittest discover -s tests
cd ..

.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\lint.py
.venv\Scripts\python.exe scripts\tool_graph_validator.py
```

预期：单测 `OK`，skill lint `status: PASS`，依赖图与 `expected-tools.json` 一致。增删工具后用 `scripts\verify_workspace.py --sync-tools` 更新名单，不要手改数量。

### 7.2 结构自检

```powershell
.venv\Scripts\python.exe scripts\check_all.py --fast
```

预期 `OVERALL: PASS`。`--fast` 含 `strict-profile`，因此要有第 6.3 节的有效 profile 和 `AWP_ROOT242`。官方支持线上故意不配 profile 时，这一条会失败；那是本仓库本地基线的约定，不是 MCP 没连上。不带 `--fast` 的 `check_all.py` 还会做 MCP stdio 握手。

### 7.3 实时冒烟（要许可证）

用官方 elbow 小算例，不要用生产算例做第一次连接。

```powershell
.venv\Scripts\python.exe -c "from ansys.fluent.core import examples as e; print(e.download_file('mixing_elbow.cas.h5','pyfluent/mixing_elbow')); print(e.download_file('mixing_elbow.dat.h5','pyfluent/mixing_elbow'))"

$env:OMP_LIVE_FLUENT = "1"
$env:OMP_LIVE_CASE = "C:\path\to\mixing_elbow.cas.h5"
$env:OMP_LIVE_DATA = "C:\path\to\mixing_elbow.dat.h5"
.venv\Scripts\python.exe scripts\live_smoke.py
```

末尾应为 `{"total": N, "failures": []}`。脚本会连接、加载、初始化、迭代 5 次、读设置/场/monitor、做 snapshot/journal，然后断开。它优先读 `.mcp.json` 里 `pyfluent-compat` 的 `env`。下载的 `mixing_elbow.*` 不要提交。

可复现的边界：

| 能复现 | 前提 |
| --- | --- |
| 服务启动、握手、单测、技能 lint | 克隆 + Python 3.12 + 本仓库依赖。不要许可证 |
| 网格/结果审计、XY 图、PyVista 出图、DPF | 你自己的 `.msh.h5` / `.cas.h5` / `.dat.h5` 或 CSV。不要 Fluent 会话 |
| 连接、设置、求解、monitor、snapshot | 已安装且已许可的 Fluent，profile 与许可证配置正确 |
| 数值逐位一致 | 同版本、同服务包、同输入、同并行与数值设置。本仓库不承诺跨版本逐位一致 |

---

## 8. 使用

### 8.1 不启动 Fluent

没有输入就不要跑这些工具。它们对缺失文件返回结构化错误，不会填 0。

| 目的 | 入口 |
| --- | --- |
| 最快看 case 元数据 | `fluent-data-offline`：先 `CaseFile` / `DataFile`，其次 `FileSession`，再次只读 `PrePost`，最后才是完整求解会话 |
| 网格区域、单元类型、BOI | `audit_mesh_h5` |
| 表面、字段范围、有界样本 | `inspect_saved_case`。只有 case、没有 data 时 `data_loaded` 为 false |
| 云图、矢量、截面、XY | `render_case_figure`、`render_xy_plot`；投稿拼图用 `journal-figure` 与 `scripts/figure_composer.py` |
| 多相或瞬态结果 | `dpf_probe_results` 的 `phase` / `time_set`，走 `.venv-dpf` |
| 量级、守恒、壁面、网格无关、图检 | `physics_oracle_check`、`compute_flux_balance`、`audit_yplus_distribution`、`compute_gci_sensitivity`、`audit_figure_vision` |

零 Fluent 导入的轻量进程是 `omp-cfd-toolkit-mcp`。它直接提供 `cfd_preflight`、`cfd_audit_run`、`cfd_audit_figure`、`inspect_case_fast`、`audit_mesh_h5`、`dpf_probe_results`、`render_case_figure`、`render_xy_plot`、`distill_pitfall`、`compose_publication_figure`，以及 `cfd://pitfalls/catalog` 和 `cfd://worker-pool/stats`。`inspect_saved_case` 与逐项 SOP 工具在主服务 `pyfluent-compat` 上；三个复合工具分发到同一套 `omp_platform` 算子。云图和 XY 优先走预热 worker 池，池接不住时才冷启动。DPF 要带上 `AWP_ROOT242`，因此每次走独立解释器子进程，不进这个池。

通量平衡不替你发明分母。不声明 `denominator` 时只给带符号净通量，`relative_imbalance` 为空。

### 8.2 连上求解器之后

阶段工具集把当前用不到的写工具从 `tools/list` 里拿掉。`frame`、`post`、`audit` 会隐藏 `run_code`、事务、切求解器、snapshot、journal 等写工具。`mesh` 和 `solve` 才把它们放回来。默认 `all` 是全量。

| `set_workflow_phase` | 这一阶段做什么 |
| --- | --- |
| `frame` | 工况换算、STEP 预检、量级、陷阱、资源、已保存 case、网格审计。不改求解器 |
| `mesh` | 连接、网格工作流状态、受控 `run_code` / 事务、`switch_to_solver` |
| `solve` | 设置、事务、journal、resilient、monitor、中断、残差守护 |
| `post` | 场样本与归约、通量、已保存 case、DPF、出图。不提供 `run_code` |
| `audit` | `y+`、GCI、实测对比、监测漂移、图检。不提供 `run_code` |

求解进行中，客户端 30 秒超时。此时只查 `session_status`（看 `operation=` 与 `state=`）。其他求解器工具立刻返回 `operation_in_progress`，并且不排队。`get_monitors` 和 `interrupt_solver` 例外，求解中可调用。完整输出在 `receipt=` 指向的 `receipts/*.json`。Windows 中文环境下 Fluent transcript 是 GBK，不要按 UTF-8 硬读。

`switch_to_solver()` 之后若 `session_handle=detached`，先 `disconnect` 再 `connect`。这个切换对网格对象不可逆。

### 8.3 新建一个本机算例

```powershell
.venv\Scripts\python.exe scripts\project_init.py my-cfd-case
```

```text
projects/my-cfd-case/
├── project.json    版本、精度、核数、输入清单
├── inputs/         只读几何、网格、case、data
├── scripts/        只服务这个算例的脚本
├── runs/           每次运行一个子目录
└── reports/        审查后的交付文档
```

1. 把只读输入复制到 `inputs/`，在 `project.json` 登记路径、大小、修改时间和 SHA-256。不要覆盖源文件。
2. 在副本上验证。不要直接改生产 case。
3. 每次求解或后处理写入 `runs/<任务>-<UTC>/`，留下 `run.json`、日志、receipts、图和输出清单。
4. 用 `.omp\skills\fluent-sim-flow\scripts\validate_run.py` 查证据是否闭合。要投稿的图再用 `journal-figure` 做 4-Pass，并打开图看，不要只看文件存在。
5. 分享时给 `project.json`、脚本、输入从哪来、以及你有权给的 `runs/` 证据。不给许可证、`server-info` 和不属于你的算例。

一次运行至少要能回答：输入是哪个文件（路径、大小、时间、SHA-256）、哪一版 Fluent 和哪份 profile、改了哪些设置、指标怎么定义、数值和单位是什么、输出在哪。许可证失败、`NaN` / `Inf`、字段没加载，都要保留原始错误。

### 8.4 正式运行怎么走

读检查、离线后处理、单张图：保持源文件只读，留下渲染或探针回执，并目视看图。正式求解、改网格或改物理、对外交付：走完整五步，写操作交给 `cfd-runner`。

```mermaid
flowchart LR
  frame["Frame 冻结目标与门禁"] --> base["Baseline 只读盘点"]
  base --> exec["Execute 检查点后最小改动"]
  exec --> verify["Verify 逐条门禁"]
  verify --> decide["Decide 分级并留下重跑入口"]
  decide -->|"未过则回到失败的那一步"| frame
```

写模式的审查链。常规 `setup` / `resume` / 参数微调可以收成两段（只读提案一次，然后 `cfd-runner` 用事务执行并由终审验收），写权限仍然只在 `cfd-runner`。

```mermaid
flowchart LR
  pre["cfd-pre-checker 只读"] --> gen["cfd-generator 只校验"]
  gen --> run["cfd-runner 唯一可写"]
  run <--> cor["cfd-corrector 只读"]
  cor --> fin["cfd-final-reviewer 只读"]
```

终审之后：

```powershell
.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\review_archive.py summarize projects\<slug>\runs\<run-id>
.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\build_report.py projects\<slug>\runs\<run-id>
```

产出 `reviews/review_summary.json` 和中文 `reviews/decision_audit_trail.md`。人工签核看这份留痕，不看模型自己的“通过”。

| 技能 | 何时打开 |
| --- | --- |
| [fluent-sim-flow](.omp/skills/fluent-sim-flow/SKILL.md) | 设置、网格、求解、收敛、守恒、资源或许可证失败、正式交付 |
| [fluent-data-offline](.omp/skills/fluent-data-offline/SKILL.md) | 只读 case/data、场与 SVAR 的路由、表达式、快照转移。不走完整求解仪式时用它 |
| [journal-figure](.omp/skills/journal-figure/SKILL.md) | Nature / Science / Elsevier / JFM / PoF / AIAA / ASME / 学位论文的图 |
| [ansys-license-recovery](.omp/skills/ansys-license-recovery/SKILL.md) | Windows 本机 FlexNet 签出失败。该技能只恢复 `1055@localhost`；Fluent 即使打印 `<Shared_Web_License_Server>` 也不改去连远程服务器。其他机器的许可证地址只写在 `ANSYSLMD_LICENSE_FILE`，不要照抄 |

汇报云图默认做面积加权的单元到节点平滑。定量统计仍用求解器原始数组，不用平滑后的像素。

---

## 9. 常见故障

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `profile_missing` / `profile_configuration_error` | 模板指向尚未生成的 profile，或 manifest 缺字段 | 第 4.3、6.3 节。官方支持线则删掉五个 profile 键 |
| `ansys-root-profile-mismatch` | `AWP_ROOT242` 与 manifest 的安装根不是同一个 | 改成同一安装。不要猜一个更新的目录 |
| `-95`、签出失败 | FlexNet 端点、服务或授权不可用 | `ansys-license-recovery`。核对 `ANSYSLMD_LICENSE_FILE` |
| `operation_in_progress` | 求解时调用了非状态工具 | 只轮询 `session_status`；运行中用 `get_monitors` 或 `interrupt_solver` |
| `session_handle=detached` | 切到求解器后句柄没接回 | `disconnect` 再 `connect` |
| `unknown_surface` / `unknown_field` | 名字不在当前 case | 用返回的 `available_*`。不要靠截断的允许值列表提前否定 |
| `monitors_unavailable` | 还没初始化或迭代 | 先初始化再少量迭代。不要返回 0 |
| `field_data_unavailable` | 没加载 data、字段未激活，或内存不足 | 加载 data，减小 `sample_limit`。默认要求约 1 GiB 空闲内存 |
| `environment_not_configured` | DPF / Workbench / ParaView 没配对 | 建对应环境并设置 `OMP_PYFLUENT_*`，或删掉该变量 |
| `semantic_search_unavailable` | 没有语义搜索依赖 | `mode="wildcard"`，或安装 `ansys-fluent-core[search]` |
| 中文 transcript 乱码 | Fluent 在中文 Windows 上输出 GBK | 按 GBK 解码 |
| 路径含 `%` | Fluent 把 `%` 当格式符 | 换路径。snapshot 和 journal 会提前拒绝 |
| 内存或 standby 不够 | 大场、多核或备用进程 | 先 `preflight_resources`。降核或降网格，用 checkpoint，不要盲目重试 |

---

## 10. 分享前看一眼

```powershell
git status --short
git status --ignored --short
git ls-files | Select-String -Pattern '\.(cas|dat|msh|trn|step|stp)$|^projects/|^runs/|server-info'
```

可以出现的是源码、技能、代理、脚本、文档、测试、配置模板、`projects/_template/`、`runs/README.md`。

不应出现：`.mcp.json`、`.vscode/mcp.json`、`.venv*`、真实 `runs/`、真实 `projects/<slug>/`、`.cas.h5` / `.dat.h5` / `.msh.h5` / `.trn`、`server-info`、许可证文件或口令。

---

## 11. 已知限制

- **官方支持**：v242 SP0 不在 PyFluent 官方 SP05 基线内。本地 `verified-mutations` 是证据结论，不是 Ansys 支持声明。
- **profile**：codegen、API 清单和 manifest 绑这台安装。换机或重装后重新生成并校验。
- **许可证**：实时求解要合法 Ansys 许可证。离线工具不签出 Fluent 许可证，但仍受 Ansys 软件条款约束。PyFluent 不支持 Fluent Pro。
- **数值**：服务包、核数、编译选项和硬件都可能改变结果。本仓库保证输入、设置和证据可追溯，不保证逐位复现。
- **平台**：命令按 PowerShell 编写。Linux / macOS 要自己换路径和虚拟环境写法，本仓库没有那些平台的基线记录。
- **Windows 中文**：transcript 按 GBK 处理。

---

## 12. 许可证与延伸阅读

本仓库代码采用 [MIT License](LICENSE)。Ansys、PyFluent、PyVista、ParaView 等遵循各自许可证，不随本仓库分发。

- 概念和边界：[docs/pyfluent-mcp-introduction.md](docs/pyfluent-mcp-introduction.md)
- 兼容层契约：[mcp-compat/README.md](mcp-compat/README.md)
- 操作硬边界：[AGENTS.md](AGENTS.md)
- 文档索引：[docs/README.md](docs/README.md)
- 工具依赖图：[docs/operations/tool-dependency-graph.json](docs/operations/tool-dependency-graph.json)
- PyFluent 文档：<https://fluent.docs.pyansys.com/version/stable/>
- PyFluent-MCP 文档：<https://fluent-mcp.docs.pyansys.com/version/stable/>

问题开在本仓库 Issue。附版本、`compatibility_report` 摘要、最小复现命令和原始错误。不要粘贴 `server-info` 或许可证口令。

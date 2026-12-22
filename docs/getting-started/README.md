# OMP Fluent 安装与使用指南

[中文首页](../../README.zh-CN.md) · [English quick start](../../README.md#quick-start) · [按场景选提示词](../prompts/README.md) · [公开算例](../../demo/README.md)

**想让 AI 代办？** 把[安装和接入提示词](../../README.zh-CN.md#offline)发给能操作本机的助手，再选[从模型到报告](../../README.zh-CN.md#live)或[公开受热通道](../prompts/README.md#walkthrough)。下面是给助手和手动排障者的操作细节。你本人需要执行的[独立授权](#approval)单独列出。

**已有 Case/Data、只想读结果**，完成前两部分就可以直接用[离线复核任务书](../prompts/README.md#offline)。纯命令行用户可以跳过 AI 接入。

| 顺序 | 这一部分要做的事 | 完成标志 |
| --- | --- | --- |
| [一、安装与离线验收](#install) | 建独立环境、选依赖、跑演示 | 6 个案例有汇总，不用 Fluent 许可 |
| [二、接入 AI 与配置审查](#connect) | 连接 MCP，验证工具与路径，按需配置模型 | 客户端能实际读取工具、规格和记忆 |
| [三、从源文件到第一次求解](#live) | 验证工作站、登记资料、冻结规格、批准并提交 | 能定位 Run、网格回执和求解作业 |
| [四、验收、恢复与多工况研究](#results) | 查收敛、处理异常、比较设计并交付 | 每个判断都有来源和适用范围 |

<a id="install"></a>
## 一、安装与离线验收

### 建立项目环境

推荐 Windows PowerShell、[Git](https://git-scm.com/downloads) 和 64 位 [Python](https://www.python.org/downloads/) 3.12（支持 3.12–3.14）。首次下载需要网络，离线是指后续不连接 Fluent。Linux / macOS 离线安装见下方折叠说明。以下两种安装方式选一种。

**让能使用本机终端的 AI 安装**：

```text
请把 https://github.com/1liuyue/omp-fluent-mcp-skills 安装到【目录】，用途是【读已有结果 / 制图 / 后续实算】。
先核对 Git、Python、已有仓库和虚拟环境。系统软件缺失或本地有冲突时先报告，不能覆盖已有工作。
只在仓库 .venv 内安装核心包和用途需要的选项，不向全局环境装包，不改许可、客户端或模型配置。
执行 pip check、omp-fluent doctor --json 和 demo/run_tier_a.py。返回实际解释器路径、安装选项、
汇总文件、案例数和一项被正确拦截的反例。区分已可做的离线工作与仍缺的实机条件。不要启动 Fluent。
```

**自己安装**：已有仓库就从仓库根目录开始，跳过前两行；已有兼容 `.venv` 就跳过第三行。新开 PowerShell 后回到仓库根目录，重新赋值 `$py` 和 `$cli`，无需激活环境或更改执行策略。

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
py -3.12 -m venv .venv
$py = '.\.venv\Scripts\python.exe'
$cli = '.\.venv\Scripts\omp-fluent.exe'
& $py -m pip install .
& $py -m pip check
& $cli doctor --json
& $py demo/run_tier_a.py
```

<details>
<summary>Linux / macOS 手动离线安装</summary>

```bash
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
cd omp-fluent-mcp-skills
python3.12 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/omp-fluent doctor --json
.venv/bin/python demo/run_tier_a.py
```

</details>

**验收**：`pip check` 无依赖冲突，`demo/.runs/tier-a/tier_a_summary.json` 中 `status: ok`、`case_count: 6`。负体积等反例应该被拒绝。`doctor` 显示 `DEGRADED` 不妨碍离线工作；`OK` 也不代表许可通过。找不到 `py` 时先用 `python --version` 确认版本；缺包时用 `& $py -m pip --version` 检查是否装到了另一个解释器。

### 按任务补装，不要求一次装全

| 用途 | 在同一环境中执行 | 还需要什么 |
| --- | --- | --- |
| 读数据、跑 Tier A、接入 MCP | 核心安装即可 | 无需 Ansys 或模型账号即可运行 CLI |
| 离线制图 | `& $py -m pip install ".[figures]"` | ParaView 路线另需 `pvpython` |
| 连接 Fluent / 运行公开基准 | `& $py -m pip install ".[fluent,figures]"` | 自备 Fluent 与许可；只连接可用 `.[fluent]` |
| Gmsh 生成、Fluent 转多面体并制图 | `& $py -m pip install ".[meshing,fluent,figures]"` | STEP 还需 FreeCADCmd；转换需 Fluent |
| 开发环境 | `& $py -m pip install -e ".[all,dev]"` | 可编辑安装，长任务期间不要更新源码 |

[安装选项](../../pyproject.toml)只装 Python 依赖。`all` 不含 DPF、Workbench 或外部软件；需要时在兼容环境单独评估 `dpf` / `workbench`。更新前先确认 Worker 已退出，保留本地改动和配置；干净跟踪分支可 `git pull --ff-only`，按原选项重装后执行 `pip check` 和 `& $py scripts/verify_release_gates.py --suite A`。回退用已知版本的独立环境，不改历史 Run。

<a id="connect"></a>
## 二、接入 AI 与配置审查

### 连接一个本地 MCP 服务

使用支持本地 **stdio MCP** 的客户端。OMP Agent 只是其中一种，不由此 Python 包安装。只接受远程 URL 的客户端不能直接使用下面的配置。先在仓库根目录执行 `(Resolve-Path .\.venv\Scripts\python.exe).Path`，将结果和实际存在的可信项目父目录分别替换到下方 JSON。Windows 路径用 `/` 或双反斜杠；Linux / macOS 用 `.venv/bin/python` 的绝对路径。

**OMP 等使用 `mcpServers` 的客户端**：备份本地配置（例如 `.mcp.json`），只合并 `omp-fluent`，不要覆盖其他服务。

```json
{
  "mcpServers": {
    "omp-fluent": {
      "command": "D:/CFD/omp-fluent-mcp-skills/.venv/Scripts/python.exe",
      "args": ["-m", "pyfluent_mcp_compat.server"],
      "env": {"OMP_FLUENT_ALLOWED_ROOTS": "D:/CFD/projects"}
    }
  }
}
```

<details>
<summary>VS Code 工作区：换用 .vscode/mcp.json</summary>

```json
{
  "servers": {
    "omp-fluent": {
      "type": "stdio",
      "command": "D:/CFD/omp-fluent-mcp-skills/.venv/Scripts/python.exe",
      "args": ["-m", "pyfluent_mcp_compat.server"],
      "env": {"OMP_FLUENT_ALLOWED_ROOTS": "D:/CFD/projects"}
    }
  }
}
```

</details>

- 从仓库根目录打开客户端或设置服务工作目录。Python 的绝对路径不会改变工作目录。也可直接运行该环境的 `omp-pyfluent-mcp` 并移除 `args`；`omp-fluent` 是管理 CLI，不是 stdio 入口。
- `OMP_FLUENT_ALLOWED_ROOTS` 多目录在 Windows 用 `;`，其他平台用 `:`。不设置时依次取 `workspace_root`、服务当前目录。私有项目与 `demo/.runs/` 是不同位置，请按需放行，不开放整盘。该限制不约束客户端自己的 shell。
- [通用示例](../../.mcp.example.json)和 [VS Code 示例](../../.vscode/mcp.example.json)含可选项。非默认用户配置才填 `OMP_FLUENT_CONFIG`。后台检查 STEP 用 FreeCADCmd；需要交互建模才另接 [FreeCAD MCP](../ai/freecad-geometry.md)。本机路径和凭据不提交。

### 验证连接，再决定是否增加审查角色

刷新服务，在新会话发送以下内容。**验收要看工具实际返回，不看模型是否能背出命令。**

```text
我要在【项目目录】使用 omp-fluent 做【离线读场 / STEP 预检 / 后续实算】。先只读验收，不 connect、不创建 Run。
列出该服务的 tools/list，用 api_discover() 对照数量。调用 env_probe()，区分可用、缺失和本任务无需的组件。
调用 api_discover(path="simulation_spec")，说明 source、boundaries、solution 各需要哪些输入；
用 memory_query(mode="l1", stage="L2", query="y+") 返回实际命中的卡片 ID。
说明指定项目是否位于服务允许的范围；无法核实时明确说未知。失败给出工具名、脱敏错误和最小修复步骤，
不要读取密钥、修改客户端配置、扩大目录权限或启动求解器。
```

预期为 29 个工具并能读取 v2 规格。服务退出先检查 JSON、解释器和 `pip check`；stdio 手动启动后等待协议输入是正常行为。支持 MCP Skills 的客户端可发现四个用户技能，否则按任务读取 [skills/](../../skills/) 中的相应 `SKILL.md`。工具数量不等于已实测的求解操作数量。

**角色配置可选**。普通体验使用客户端已有模型。正式计算按[审查策略](../ai/multi-model-review.md)分工：常规算例由规划、执行、审查依次完成；改网格、模型、边界或正式交付，在执行前增加预审，终审使用新上下文，只读任务、判据和磁盘证据。只复核已有结果不补算。

OMP 用户先在客户端登录，再将[角色模板](../../.omp/config.example.yml)合并到本机 `.omp/config.yml`。将 `cfd_planner`、`cfd_runner`、`cfd_review` 设为实际可用的完整模型 ID；检查 `retry.fallbackChains`，规划和执行不得回退到审查族。获准后再做最小探活，核对实际响应模型和回退记录。只有一个模型族就交人工独立复审，不把同一会话自检称为独立审查。

<a id="live"></a>
## 三、从源文件到第一次求解

### 验证工作站与公开基准

实机目标为 Windows 上的 **Fluent 2024 R2，24.2.0 SP0**。当前自动求解路线面向已适配的稳态、压力基、单流体工况。瞬态、多相、反应流等不能仅凭 Fluent 本身具备该功能就认为平台支持。

```powershell
& $cli doctor --json
$env:AWP_ROOT242
& $py demo/run_tier_b.py --dry-run
& $cli profile status
```

1. **依赖与路径**：确认 `missing_required`、`ansys_fluent_core`、`ansys_v242_root`。若环境变量为空，先确认安装位置，再执行 `$env:AWP_ROOT242 = Read-Host '实际 v242 根目录'`，不是 `fluent.exe`。客户端、资格验证和 Worker 需要相同工作目录和环境，修改后重启相应客户端。`& $cli config --dry-run --ansys-root $env:AWP_ROOT242` 可预览用户配置，按需加入 `--freecad-exe`、`--pvpython` 的实际路径，确认才去掉 `--dry-run`。Windows 默认配置在 `%APPDATA%\omp-fluent\config.toml`。
2. **版本档案**：已有匹配档案只需 `& $cli profile verify`。仅首次或确认更换构建时，从本机版本信息取得真实 Build ID，执行下方建档命令。锁文件位于 `.omp/runtime/pyfluent-profiles/v242-sp0/`；变更后须重验实机操作，不复制别人的档案。
3. **许可与操作**：许可就绪只认功能签出探针 `PROBE_PASS`，没有回执就是未知，先确认签出消耗和超时。`api_discover(capabilities=true, dimension=3)` 按维度查操作，二维改为 `2`。`verified_live` 还要核对构建和证据 Run；`declared_offline` 不等于已实测，`unavailable` 不能靠普通授权绕过。

```powershell
# 仅首次建档或确认更换构建时使用
$build = Read-Host '本机 24.2.0 SP0 的真实 Build ID'
& $cli profile generate --ansys-root $env:AWP_ROOT242 --build-id $build
& $cli profile verify
```

第一次建议按[公开 B01 操作与验收](../../demo/README.md#live)完成一个小算例。`--prepare` 会创建 B01、B02 两个 Run 并提案；只审批需要的那一个，`--live` 才会实算。检查 `solve/qualification.json` 和终解重载记录。**公开示例、手动 Worker 和研究调度是不同入口，同一 Run 只选一种。**

<a id="run"></a>
### 登记自己的资料，确认规格再冻结

先从[仿真任务书](../prompts/README.md)选最接近的一份。把原始任务与确认结论保存成 UTF-8 文本。以下示例从外部登记已确认的 STEP；项目名、父目录和路径按实际替换，父目录须在 MCP 允许范围内。

```powershell
& $cli init-project 'D:\CFD\projects' duct-01 --prompt-file 'D:\CFD\source\task.md'
$project = (Resolve-Path 'D:\CFD\projects\duct-01').Path
& $cli register-input $project --category geometry --file 'D:\CFD\source\fluid.step'
```

| 手上的源文件 | 准备方式 | 进入求解前要核实 |
| --- | --- | --- |
| 图纸、实体装配体 | 图纸用 `--category drawings`，草稿只写 `work/geometry/` | 尺寸核对、双签核后 `promote-geometry`，不直接登记草稿 |
| 已确认的流体域 STEP | `fluent-watertight-polyhexcore` 或适合简单平面端盖的 `gmsh-hxt-bl-poly` | 单位、端口几何与角色、棱柱层空间、转换前后体积与面积 |
| 米制 Fluent 网格 | 已登记网格直接作为源；需受控导入时用 `external-mesh-import` | 来源、拓扑、区域和质量；未知单位不能猜，二维须给厚度 |
| 已保存的解 | 配对登记同目录同名 `.cas.h5` 与 `.dat.h5` | `case_data`、两份摘要和 `initialization: resume`，不能重新初始化 |

`inputs/` 登记后只读。用 `inputs/input_manifest.json` 的 `rel_path`、SHA-256 填写 `project.json`。`init-project` 不是完整物理规格。请 AI 按 `api_discover(path="simulation_spec")` 给出差异预览，核对物性、区域映射、边界、参考尺度、初始化、末阶段二阶格式、启用方程限值、守恒和工程量窗口、预算。区分在线可监控量和必须从保存场复算的量。参考[公开输入](../../demo/tier_b_inputs.py)和[带监控的设置](../../demo/m2_runs.py)。

准备论文图时，把期刊指南在确认方案前交给助手。请它在 v2 项目中列出能直接生成的 `figures` 和可选的 `figure_style`，核对保存的变量、测面、栏宽、字号和字体。连续云图默认平滑显示。若要逐格核对超限位置，提前告诉助手保留原始单元值。后续自动出图沿用冻结版式，详见[排版参数](../../skills/journal-figure/references/publication.md#presets)和[平滑规则](../../skills/journal-figure/references/publication.md#smoothing)。

确认项目规格后，使用 MCP `create_run` 或以下 CLI **任选其一**。Run 是冻结的一次执行；保存好 `input/spec-snapshot.json` 和 `.evidence/state.db`。变更工况另建 Run，不手改快照、台账或历史终解。

```powershell
& $cli init-run --project-dir $project --run-id baseline-01 --decision 'Approved baseline'
$run = Join-Path $project 'runs\baseline-01'
```

### 预览、带外批准与网格验收

有网格配方先执行 `& $cli mesh-build $run` 预览。让 AI 在 `frame` 层用 `grant_manage(action="propose", scope="write-approved", allow_actions=...)` 申请本阶段需要的动作。受控建网格需 `mesh`、`qualify`；求解需 `solve`，未实测操作另走资格流程，冻结图件还需 `deliver`。不要默认加 `recover`。

<a id="approval"></a>
### 操作者本人批准一次计算

可以对助手说「请列出计算编号、要改什么、资源上限和停下来的条件。把这次批准所需的步骤准备好，告诉我在哪个窗口确认。等我操作后先核对授权，再继续。」

请用自己打开的终端，核对路径和申请范围，再按提示确认。确认前可以拒绝或要求缩小范围。超时请让助手重新提案。审批只针对当前 Run。下方示例供助手解释和操作者核对。

**以下命令仅由操作者在独立终端执行**。核实 Run、动作、预览和资源，输入该 Run 的 `challenge_nonce`（有效期 3600 秒）。聊天回复不激活 Grant，密钥、审批令牌和 `server-info` 不发给 AI。

```powershell
$run = Read-Host '已审查的 Run 绝对路径'
$nonce = Read-Host '该 Run 的 challenge_nonce'
.\.venv\Scripts\omp-fluent.exe grant approve $run --nonce $nonce --grantor $env:USERNAME --require-tty
```

批准后才按原预览摘要和幂等键提交；建网格时给 `mesh-build` 加 `--preview-sha256` 和 `--key`。检查区域、体积、最小正交质量、适用偏斜与台账登记的网格摘要。负体积、非法数值、端口歧义均停止。`mesh_audit` 只读，不代替面积登记或[网格事务](../architecture/storage-and-saga.md#受控三维网格)。

<a id="worker"></a>
### 将自己的 Run 交给 Worker

确认网格已就绪、求解授权已生效、没有未决事务且尚未连接或排队。让 AI 在 `solve` 层预览 `cfd_transaction(dry_run=true, patch={"solve_spec":true}, ...)`，核对计划后只用 `solve_control(action="submit", run_dir=...)` 提交一次，取得 `job_id` 和 `queued`。不要再手动 `connect` 或另行提交求解事务。

在同一仓库根目录另开终端，使用相同的 Profile 和环境变量：

```powershell
$run = Read-Host '已排队的 Run 绝对路径'
.\.venv\Scripts\python.exe -m omp_fluent_mcp.worker $run
```

保持工作站与 Worker 终端运行，AI 客户端可以退出。只处理一次批队列可用 `--drain <可信根目录>`，常驻串行调度用 `--watch <可信根目录>`，不要指向整个磁盘。

<a id="results"></a>
## 四、验收、恢复与多工况研究

### 按证据判断算到哪里、能否使用

在设有 `$run` 的终端执行：

```powershell
.\.venv\Scripts\omp-fluent.exe inspect-artifacts $run --verify-hashes
Get-Content -Raw -Encoding UTF8 (Join-Path $run 'solve/final/reload-receipt.json')
```

1. **执行状态**：运行中看 `solve_monitor` 的 `solve_job.latest`，`heartbeat_utc` 只表示续租。`last_committed` 不是实时步号。`completed` 只说明事务提交。
2. **数值证据**：终解保存后核对 `stages[].stop`、`methods.settings_audit`、残差、适用守恒、壁面 y⁺ 和连续的工程量窗口。达到迭代上限不等于收敛。缺少场、单位或历史时记 `UNKNOWN`，不按零处理。
3. **工程判据**：按任务书的测面、法向、单位和加权方式复算。核对网格与实测误差再下结论。需要交付时检查 `result/` 的图件、清单和报告，执行 `& $cli build-report $run --check`。`EVIDENCE-COMPLETE` 只表示机械证据齐全，`Physical PASS` 必须由人带外签发。

### 异常时先保护最后一个可信状态

| 现象 | 下一步 |
| --- | --- |
| `permission_denied` / `layer_blocked` | 查会话、Run、阶段和生效授权，不扩大无关权限。 |
| `stale_preview` / `stale_job_preview` | 先对照输入和主机状态，再重新预览，不重复提交。 |
| `spec_snapshot_tampered` / `spec_snapshot_missing` | 停止并核对登记与摘要，不重写旧快照。 |
| `resumable` | 对账，确认旧进程树退出、检查点完整后才显式 `resume` 并重启 Worker。 |
| `unknown-interrupted` | 保持写冻结，必要时仅紧急 `interrupt`，由人核实后带外 `recover-tx`。 |

追加迭代与恢复原作业不是一回事。先用[中断与续算任务书](../prompts/README.md#resume)分类。清理只先做 `cleanup_run(dry_run=true)`；未核清续算、研究和审计依赖前保留检查点，实际清理需 `deliver`。

<a id="study"></a>
### 从一个合格基准扩展到多个工况

先用[公开样本离线预览](../../demo/README.md#preview)。自己的研究从带监控的稳态 v2 冷启动基准开始。按[三网格验证](../prompts/README.md#study)或[固定网格筛选](../prompts/README.md#screening)定义变量、目标和预算。以下参数接在 `omp-fluent study` 后面。

| 阶段 | 命令参数 | 结果与限制 |
| --- | --- | --- |
| 预算 | `preview <项目> --plan <计划.json>` | 只读矩阵、摘要、预留核秒，不启动求解 |
| 冻结 | `create <项目> --plan <计划.json>` | 新建控制 Run，不等于单个计算点 |
| 提案 | `propose <控制Run> --point <点名>` | 逐点带外审批；热启动须先核对同尺度父解 |
| 执行 | `run <控制Run> --point <点名>` | 管理网格与 Worker；自适应网格整组调度，省略 `--point` |
| 对照 | `report <控制Run>` | 只读，不隐藏失败点。`--plot` 另需控制 Run 的 `deliver` 和绘图依赖 |

迭代波动掩盖网格差时先评估续算；出口影响要比较相同空间位置。筛选的观测非支配集不等于最优解。派生研究不继承授权。详见[网格、模型、出口对照与耐久性判据](../architecture/storage-and-saga.md)。

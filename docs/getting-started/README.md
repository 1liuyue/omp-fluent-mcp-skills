# OMP Fluent 使用路线

[中文首页](../../README.zh-CN.md) · [安装](01-project-config.md) · [接入 AI](02-omp-agent.md) · [可选角色](03-model-connect.md) · [任务 Prompt](../prompts/README.md)

## 选一条路线，不用把全部软件装一遍

| 我想完成 | 做到哪里就可以停 | 成功标志 |
| --- | --- | --- |
| 看看平台能做什么 | [核心安装](01-project-config.md#install) → [Tier A](../../demo/README.md) | 看到 6 个离线示例的汇总 |
| 让助手读取已有解 | 核心安装 → [stdio 接入](02-omp-agent.md) → [只读 Prompt](../prompts/README.md#offline) | 工具返回可追溯的数据，不启动求解器 |
| 从图纸开始 | [FreeCAD 建模](../ai/freecad-geometry.md) → 双签核 → [项目输入](#run) | 有单位、尺寸核对表和已登记的单个封闭流体实体 |
| 第一次使用 Fluent | [工作站准备](01-project-config.md#live) → [公开 B01/B02](../../demo/README.md#live) | 看到本次 Run 的实测指标与重载回执 |
| 做自己的算例 | [项目与 Run](#run) → [Worker](#worker) → [结果核对](#results) | 设置一致，知道为何停止、哪些量达标 |
| 比较多个工况 | [离线预览示例](../../demo/README.md#preview) → [研究](#study) | 能说明预算、对照变量和不能下的结论 |

**适用范围**：下面的实算路径面向当前已适配的稳态、压力基、单流体工况。先查 v2 Schema 和本机构建实测项。不要把瞬态、多相、反应流或任意高级模型默认当作已支持。离线检查、网格质量、数值收敛和实验验证是不同层次的结论。

<a id="run"></a>
## 用自己的文件：从项目到一次 Run

项目保存源输入和可编辑的 `project.json`。Run 是按该项目冻结的一次执行。以下示例在仓库根目录的 PowerShell 执行。用真实源文件替换示例路径；如果已在项目中登记，不要重复导入。

### 1. 先把问题说清楚

```text
我想算【工程问题】，手头有【图纸 / STEP / 网格 / Case 与 Data，绝对路径】。
介质和单位【填写】，入口、出口、壁面【填写】，关注【量、取样位置、加权方式、容差】。
资源上限【核数、内存、墙钟时间、磁盘保留量】。只做只读检查和方案，不启动 Fluent。
请把输入事实、需要我确认的假设和缺失项分开列出，特别检查坐标单位与边界角色。
```

将原始任务和确认结论存为 UTF-8 文本。若路径有空格，按下面的方式加引号。示例假设输入来自项目外部，不是待签核的 FreeCAD 草稿。

```powershell
$cli = '.\.venv\Scripts\omp-fluent.exe'
& $cli init-project .\projects duct-01 --prompt-file 'D:\CFD\source\task.md'
$project = (Resolve-Path .\projects\duct-01).Path
& $cli register-input $project --category geometry --file 'D:\CFD\source\fluid.step'
```

- 原始图纸使用 `--category drawings`。FreeCAD 草稿只写 `work/geometry/`，按[尺寸核对与晋级](../ai/freecad-geometry.md)双签核后运行 `promote-geometry`，不要绕道直接登记草稿。
- `inputs/` 是登记后的只读副本。用 `inputs/input_manifest.json` 中的 `rel_path` 和 SHA-256，不能手填虚构哈希或提交时换路径。原始文件变动则另行登记和冻结。
- 已有解要配对登记同目录同名的 `.cas.h5`、`.dat.h5`，声明 `case_data`、两个摘要和 `initialization: resume`。不重新初始化。仅离线看场不要求创建项目。

### 2. 确认 v2 规格，再冻结

`init-project` 只建立项目起点。让助手用 `api_discover(path="simulation_spec")` 核对字段；[公开输入生成示例](../../demo/tier_b_inputs.py)和[带监控的示例](../../demo/m2_runs.py)可参考。**未确认规格时不要先创建 Run**。

```text
请按 v2 Schema 为【项目目录】准备 project.json 差异预览。使用已登记源、实际单位和区域，
列出物性、源项、边界、参考长度、二维厚度（如适用）、初始化、各阶段格式、每批步数、
各方程残差限、适用守恒与工程目标窗口、资源上限。末阶段不得一阶迎风。
未知量先问我，不直接沿用示例值。我确认后再保存项目规格；暂不启动、授权或求解。
```

确认后只选一种创建方式：MCP `create_run`，或下面的 CLI。不要对同一路径执行两次。

```powershell
& $cli init-run --project-dir $project --run-id baseline-01 --decision 'Approved baseline'
$run = Join-Path $project 'runs\baseline-01'
```

检查 `input/spec-snapshot.json` 和 `.evidence/state.db`。它们分别是本次冻结规格和运行台账。更改工况应新建 Run，不手改快照、台账或历史终解。

### 3. 按来源选网格路径

| 来源 | 路线 | 先核对 |
| --- | --- | --- |
| 已确认的 STEP | `fluent-watertight-polyhexcore` | FreeCADCmd、端口几何匹配、Fluent Meshing 许可 |
| 简单平面端盖 STEP | `gmsh-hxt-bl-poly` | FreeCADCmd、Python `gmsh`、棱柱层空间、Fluent 转换前后区域与体积 |
| 外部米制 Fluent 网格 | `external-mesh-import` | 来源软件、拓扑、单位和体积；不能仅凭文件扩展名通过 |

有 `mesh` 配方的 Run 用 `& $cli mesh-build $run` 预览；对应 `mesh` 层独占事务 `{"build_mesh":true}`。人工审批后才可附 `--preview-sha256` 和 `--key` 提交。区域匹配有歧义、单位未知或负体积时停止。没有网格配方的已登记米制网格不必重新划分。详见[受控网格](../architecture/storage-and-saga.md#受控三维网格)。

### 4. 人工审批一次具体操作

AI 在 `frame` 层提出 `grant_manage(action="propose", scope="write-approved", allow_actions=...)`。先看 Run 路径、申请动作、预览、资源上限。`mesh`、`solve`、`recover`、`deliver` 按需申请；首次实测才额外核准对应 `qualify` 要求。`switch_to_solver` 同样需要 `mesh` 权限。聊天中的“同意”不是授权。

**以下只由操作者在独立终端执行**。核对 `Run` 与挑战码一一对应；挑战码有效期 3,600 秒。不要把密钥、签名令牌或 server-info 发给助手。

```powershell
$run = Read-Host '已审查的 Run 绝对路径'
$nonce = Read-Host '该 Run 的 challenge_nonce'
.\.venv\Scripts\omp-fluent.exe grant approve $run --nonce $nonce --grantor $env:USERNAME --require-tty
```

如有 HMAC 策略，按宿主审批流程操作。实际提交要使用同一份预览摘要及幂等键；若前提改变就重新预览。授权不等于准许更改冻结边界或放宽判据。

<a id="worker"></a>
## 把求解交给独立 Worker

手动 Worker 与 `study run`、`demo/run_tier_b.py --live` 是不同入口，**同一个 Run 不要同时使用**。下面只适用于准备完毕、有必要授权、尚未连接 Fluent 的 v2 Run。

```text
对【Run 绝对路径】只读核对快照、网格提交、授权、队列和未决事务。前置齐全且未连接时，
切到 solve，预览 cfd_transaction 的 patch={"solve_spec":true}。检查通过再用
solve_control(action="submit") 排队。只提交一次，返回 job_id、state 与独立启动命令。
不要再用 connect 或其他求解路径重复执行。
```

看到 `queued` 后在**另一个终端**从同一仓库根目录启动。保持 Worker 所在终端和机器运行；AI 客户端可以退出。长任务期间不要切换分支或更新环境。

```powershell
$run = Read-Host '已排队的 Run 绝对路径'
.\.venv\Scripts\python.exe -m omp_fluent_mcp.worker $run
```

批处理可改用 `--drain <可信根目录>` 处理一次队列，或 `--watch <可信根目录>` 常驻串行处理。不要指向无关项目。`solve_monitor` 的 `solve_job.latest` 是实测批次；`heartbeat_utc` 只表示租约。每批检查原生报告，接近收敛或达到分段条件才写完整检查点。最终用连续 Case/Data 样本核对工程量，不以进程存活判定收敛。

<a id="results"></a>
## 读结果和处理异常

```powershell
.\.venv\Scripts\omp-fluent.exe inspect-artifacts $run --verify-hashes
```

| 看到什么 | 应该检查什么 |
| --- | --- |
| `completed` | `solve/final/reload-receipt.json` 的 `stages[].stop`、残差、适用守恒、目标窗口和 `methods.settings_audit`。触及步数上限不等于收敛。 |
| 缺少证据 | `UNKNOWN` 不是零。核对 Case/Data、字段分片、单位、摘要和适用项，保留重算所需的 `solve/checkpoints/`。 |
| `permission_denied` / `layer_blocked` | 核对本次会话和 Run 的阶段与授权范围，不申请无关权限。 |
| `stale_preview` / `stale_job_preview` | 比较输入、预览与主机状态，重新审查差异后再决定，不能直接重发。 |
| `spec_snapshot_tampered` / `spec_snapshot_missing` | 停止，核查原始登记和哈希；不要在旧 Run 重新冻结。 |
| `resumable` | 对账并确认旧进程树已退出、检查点完整，才显式 `resume` 并重新启动 Worker。 |
| `unknown-interrupted` | 写入冻结。先只读核实事务和现场，必要时仅紧急 `interrupt`；有证据后由人带外 `recover-tx`。不要自动宣称回滚成功。 |

`result/` 下的报告和图件取决于是否执行交付步骤。`EVIDENCE-COMPLETE` 只表示相应机械证据齐全；最终 `Physical PASS` 由人独立签核。见[故障与交付 Prompt](../prompts/README.md#ops)。

<a id="study"></a>
## 做一组试验

[先用公开固定网格离线预览](../../demo/README.md#preview)。自己的研究需要有监控的稳态 v2 冷启动基准、明确的时间与磁盘预算。用项目的真实角色调整计划，**不要直接套用示例尺寸、物种和容差**。

| 阶段 | `omp-fluent study` 后的参数 | 影响 |
| --- | --- | --- |
| 预算 | `preview <项目> --plan <计划.json>` | 只读，查看点、摘要和预留核秒 |
| 冻结 | `create <项目> --plan <计划.json>` | 创建研究控制 Run，记录返回的路径 |
| 提案 | `propose <控制Run> --point <点名>` | 按点提案，操作者逐个审批；热启动要等父点完成 |
| 执行 | `run <控制Run> --point <点名>` | 管理网格与 Worker；自适应网格必须整组运行，省略 `--point` |
| 复核 | `report <控制Run>` | 只读，不隐藏失败点；`--plot` 另需控制 Run 的 `deliver` 和制图依赖 |

`study` 的控制 Run 不等于某个求解点。新派生的研究和点不继承人工授权。下一步：[研究 Prompt](../prompts/README.md#study) · [GCI、模型、出口对照与耐久性参数](../architecture/storage-and-saga.md)。

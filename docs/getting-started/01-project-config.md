# 1 · 安装、检查与更新

[使用路线](README.md) · [下一步：连接 AI](02-omp-agent.md) · [实机准备](#live)

目标是先确认本机可以读取和验证数据，再按需增加求解、网格或制图能力。下文用 Windows PowerShell；[英文首页](../../README.md#quick-start)提供 Linux / macOS 离线命令。所有相对路径都从仓库根目录执行。

<a id="install"></a>
## 先选一种安装方式

### 让能操作本机终端的 AI 代装

```text
请在【目标目录】安装 https://github.com/1liuyue/omp-fluent-mcp-skills 。本次只跑离线示例。
先查 Git、Python 3.12 和已有目录。缺系统组件时先给安装来源和影响，等我确认；
有仓库就复用，有本地修改先报告，不覆盖。只在项目 .venv 内用 python -m pip install .。
运行 pip check、omp-fluent doctor --json 和 demo/run_tier_a.py，返回解释器路径、
实际 case_count、summary_path 和一个被拦截的反例。不要启动 Fluent、改许可或配置模型。
```

### 手动安装

需要 [Git](https://git-scm.com/downloads) 和 [Python](https://www.python.org/downloads/) 3.12–3.14，推荐与 CI 相同的 64 位 3.12。首次安装需联网下载包；这里的“离线”指后续操作不连接 Fluent、不消耗其许可。已有 checkout 时跳过前两行，已有兼容虚拟环境时跳过第三行。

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

`$py`、`$cli` 只在当前 PowerShell 窗口有效。新开终端先回到仓库根目录，再执行这两行变量赋值。无需激活虚拟环境或更改 PowerShell 执行策略。

**预期**：`pip check` 无依赖冲突，演示输出 `status: ok`、`case_count: 6`。打开 `demo/.runs/tier-a/tier_a_summary.json` 看明细。`doctor.overall` 由能否找到 v242 目录决定：`DEGRADED` 不影响离线检查，`OK` 也不能证明客户端、许可或求解已就绪。

**排障**：找不到 `py` 时用 `python --version` 确认版本，再用该解释器创建 `.venv`。缺少 `psutil`、`h5py` 等包时，先核对 `& $py -m pip --version` 的路径，重新从项目根安装 `.`，不要向全局解释器逐个补包。完整离线验收：`& $py scripts/verify_release_gates.py --suite A`，包括 Git 检查、静态与单测、6 个演示和模拟后端冒烟。

## 按任务补组件

安装参数来自 [pyproject.toml](../../pyproject.toml)。下表是选项，不是要求逐行执行。

| 要做的事 | 同一虚拟环境中的命令 | 额外条件 |
| --- | --- | --- |
| 已有结果核验、Tier A、stdio MCP | `& $py -m pip install .` | 不要求 Fluent 或模型账号 |
| 离线制图、研究图 | `& $py -m pip install ".[figures]"` | ParaView 路线另需 `pvpython` |
| 连接 Fluent | `& $py -m pip install ".[fluent]"` | Ansys 软件与许可另装 |
| B01/B02 预检与实机示例 | `& $py -m pip install ".[fluent,figures]"` | 预检也检查 Matplotlib |
| STEP → Gmsh → Fluent 转多面体 | `& $py -m pip install ".[meshing,fluent]"` | FreeCADCmd、同一 Python 可导入 `gmsh`，转换需 Fluent |
| 开发工作站 | `& $py -m pip install -e ".[all,dev]"` | 可编辑安装，供开发；不建议在长任务运行时更新源码 |

`all` 包含 Python 侧的网格、求解和制图依赖；并不安装外部程序、DPF 或 Workbench。后两者如需单独评估，使用各自兼容的独立环境与 `dpf` / `workbench` 选项。没有实算需求可直接[连接 MCP](02-omp-agent.md)。

<a id="live"></a>
## 实机准备：四项检查分别看

### 1. 安装路径和环境变量

目标为 Windows 上的 **Fluent 2024 R2，24.2.0 SP0**。不是对其他补丁、版本或全部 PyFluent 操作的兼容承诺。先看 `& $cli doctor --json` 的 `ansys_fluent_core`、`ansys_v242_root` 以及任务所需的 `freecad_cmd`、`paraview_pvpython`。

```powershell
$env:AWP_ROOT242
Test-Path -LiteralPath "$env:AWP_ROOT242" -PathType Container
& $py demo/run_tier_b.py --dry-run
```

空值时先确认真实的 `v242` 根目录，不是 `fluent.exe`。可用 `$env:AWP_ROOT242 = Read-Host 'v242 安装根目录'` 在当前终端设置。**MCP 客户端、资格验证和 Worker 都要继承同一路径**；只写 `config.toml` 可能让 `doctor` 找到目录，但不能代替实机能力核对使用的环境变量。

如需登记软件，先预览，再在确认后去掉 `--dry-run`。只传实际存在的选项。Windows 默认 `%APPDATA%\omp-fluent\config.toml`，其他平台默认 `$XDG_CONFIG_HOME/omp-fluent/config.toml` 或 `~/.config/omp-fluent/config.toml`。可用 `OMP_FLUENT_CONFIG` 指向已有文件。不要把许可证端点或个人路径提交到仓库。

```powershell
& $cli config --dry-run --ansys-root $env:AWP_ROOT242
# 可选：把路径替换为实际文件；不用的选项删去
& $cli config --dry-run --freecad-exe 'D:\FreeCAD\bin\FreeCADCmd.exe' --pvpython 'D:\ParaView\bin\pvpython.exe'
```

### 2. 本机版本档案（Profile）

先执行 `& $cli profile status`。已有匹配档案只需 `& $cli profile verify`。**仅首次建档或已确认更换构建时**执行下一段。Build ID 从本机 Fluent 版本信息或已核实的启动记录读取，不能照抄别人机器的值。找不到就停止，不填 `unknown` 冒充可用。

```powershell
$build = Read-Host '本机 24.2.0 SP0 的真实 Build ID'
& $cli profile generate --ansys-root $env:AWP_ROOT242 --build-id $build
& $cli profile verify
```

默认档案位于仓库 `.omp/runtime/pyfluent-profiles/v242-sp0/`。重新生成会改变摘要，旧操作回执不能直接沿用。不要为了消除报错而覆盖原档案。实机验证期间保持同一工作目录，避免切换 checkout。

### 3. 许可与操作能力

- `--dry-run` 的 `missing_required` 只说明 Python 依赖。`profile verify` 只检查档案。许可仅以受控功能签出探针的 **`PROBE_PASS`** 为准；没有探针回执就标记未知。需要签出测试时请先确认许可消耗和超时，见[许可排障 Prompt](../prompts/README.md#ops)。
- 通过 MCP 的 `api_discover(capabilities=true, dimension=3)` 查看具体操作，二维改为 `2`。`declared_offline` 是有代码但没有对应实测证据；`verified_live` 还要核对 Run 和构建。`unavailable` 不能用普通授权绕过。

### 4. 首次试算

按[公开资格示例](../../demo/README.md#live)先完成一个小 Run。先看 `--prepare` 输出，逐个审批后再 `--live`。用最终重载回执、解析解或守恒指标判断，而非凭进程退出码做工程签核。

```text
只读检查我当前仓库和虚拟环境：分开报告 Python 依赖、AWP_ROOT242 与配置是否一致、
Profile 完整性、许可探针证据及【2D / 3D】操作实测状态。只查看已知安装位置，隐藏私有信息。
缺项时给最小修复步骤，不自动覆盖 Profile、不启动软件、不执行授权。
```

## 更新与回退

等所有 Worker 退出后再更新。先保存本地工作，检查 `git status --short`；有未提交修改先处理，不强制重置。干净的跟踪分支可 `git pull --ff-only`，再用原有选项重装、`pip check`、跑 Suite A。出问题时用已知可用版本和独立环境排查，不修改历史 Run。PyFluent、工具清单或 Fluent 构建变化时重核 Profile 和实测操作。

```text
请在【仓库】只读检查后台任务、未提交修改、Python 版本和已安装选项。
列出更新、验证及回退方案；等我同意后只更新这个虚拟环境，保留用户配置和全部 Run。
完成后报告 pip check、Suite A 和需重新验证的实机能力，不自行升级 Ansys 或启动求解。
```

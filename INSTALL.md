# Windows 安装与第一次验收

本文件是完整指南，覆盖两条路径：源码安装（§§1–7 全量）与构建产物安装（wheel + `offline-demo.zip`）。从构建产物开始时，ZIP 内的 [QUICKSTART.md](QUICKSTART.md) 是短版入口，只到 Codex 首条离线 Prompt；实时主服务、技能、项目模板与正式运行仍按本文件回到源码或额外下载 `skills.zip`。推荐 64 位 Python 3.12 和 PowerShell。首次安装需要依赖源或本地 wheelhouse。运行已装好的离线 Demo 不需要 Ansys。不要在 Ansys 内置 Python 或系统 Python 中装项目依赖。

| 路径 | 覆盖范围 | 需要额外获取 |
| --- | --- | --- |
| 源码 checkout | §§1–7 全部 | 无 |
| wheel + `offline-demo.zip` | wheel、六项 Demo、doctor、Codex、首条 Prompt | 技能取 `skills.zip`；§§5–7 取源码 |

## 1 · 新建独立环境

### 源码路径

已有本仓库时从第三行开始。每次重新打开 PowerShell 都要在仓库根目录重设 `$py`。

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
Set-Location omp-fluent-mcp-skills
py -3.12 -m venv .venv
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $py -m pip install -e ".\packages\omp-fluent-mcp"
& $py -m pip check
& $py -m omp_fluent_mcp.cli --help
```

需要 PyVista、VTK 和 Matplotlib 时用 `& $py -m pip install -e ".\packages\omp-fluent-mcp[figures]"`。开发者可改为 `[figures,test]`。DPF、Workbench 分别使用 `.venv-dpf` 和 `.venv-workbench`，配置时传 `--dpf-python` 或 `--workbench-python` 的绝对路径。无需安装 ansys-fluent-visualization。

### 构建产物路径

在新目录中放入同一次发布的 wheel、`offline-demo.zip` 和 `SHA256SUMS`。按上面的 venv 命令创建 `$py`，然后执行下列命令；随后按随包 [QUICKSTART.md](QUICKSTART.md) 完成 §§1–4。压缩包内没有 Ansys、Python 依赖、许可证、`projects/_template` 或完整 `docs/`。已有同名目录请先选新的解压位置。

```powershell
Get-FileHash .\omp_fluent_mcp-*.whl -Algorithm SHA256
$wheel = Get-Item .\omp_fluent_mcp-*.whl
& $py -m pip install $wheel.FullName
Expand-Archive .\offline-demo.zip -DestinationPath . -Force
```

核对发布目录中的 SHA256SUMS。无网络的机器需要另备适合本机的全部依赖，可在安装命令中添加 `--no-index --find-links D:\wheelhouse`。

## 2 · 在接入客户端前验证

```powershell
& $py demo\verify.py
& $py demo\verify.py --server toolkit --record
& $py demo\verify.py --server compat
```

按顺序验证算子、工具箱服务和主服务离线档。三次都应退出 0。圆管输出 Re 500，热阻输出 400 W，最后的缺项示例返回 UNKNOWN。若第一条通过、后两条失败，优先看 stdio 日志、启动解释器和 `tools/list`。[查看结果说明](demo/README.md)。

## 3 · 创建本机配置

以下命令为本次安装单独创建用户配置。已有配置时保留原文件，单独运行 doctor。setup 的 `--allow-missing-ansys` 允许只有离线依赖的机器完成配置。

```powershell
$cfg = Join-Path $env:LOCALAPPDATA "omp-fluent\offline.toml"
$workspace = Join-Path $PWD "projects"
New-Item -ItemType Directory -Force -Path $workspace | Out-Null
if (!(Test-Path $cfg)) {
    & $py -m omp_fluent_mcp.cli setup --config $cfg --workspace $workspace --allow-missing-ansys --tool-profile offline
}
& $py -m omp_fluent_mcp.cli doctor --config $cfg --target offline --server toolkit --handshake
```

`doctor` 报告每项检查，缺少可选组件时按自身任务决定是否安装。检查握手项是否成功。握手只启动 MCP 服务并检查工具发现。它无法证明许可证可签出或求解器可启动。

## 4 · 接入一个客户端

以下命令选择一条执行。复制输出中的服务条目，合并到已有配置，保留其他服务。`--out` 只能创建新文件。生成内容包含本机绝对路径，迁移机器需重做，勿提交或贴到公共 Issue。

```powershell
& $py -m omp_fluent_mcp.cli mcp-config --config $cfg --server toolkit --client codex
& $py -m omp_fluent_mcp.cli mcp-config --config $cfg --server toolkit --client claude
& $py -m omp_fluent_mcp.cli mcp-config --config $cfg --server toolkit --client antigravity
& $py -m omp_fluent_mcp.cli mcp-config --config $cfg --server toolkit --client vscode
```

| 客户端 | 合并位置 |
| --- | --- |
| Codex | 用户 `.codex/config.toml` 的 `mcp_servers` 下对应 TOML 子表，避免重复声明 |
| Claude / Antigravity | 客户端 MCP JSON 的 `mcpServers` 对象中，仓库示例见 [.mcp.example.json](.mcp.example.json) |
| VS Code | `.vscode/mcp.json` 的 `servers` 中，见[示例](.vscode/mcp.example.json) |

重载客户端后，粘贴以下提示词。若主服务在另一个目录，请先核对生成的 command 和 args 是否仍指向本项目虚拟环境。

> 只通过新配置的 toolkit 获取 tools/list。确认存在 cfd_preflight 后，调用 operating_scales。ρ=1000 kg/m³，速度 0.05 m/s，直径 0.01 m，动力黏度 0.001 Pa·s，面积 7.85398163397e-5 m²。返回 Re、单位和原始 action 名称。禁止连接 Fluent。若工具不可见就报告缺项。

## 5 · 可选的实时主服务

本节要求源码 checkout；构建产物没有 `scripts/` 或 runtime profile。实时路径需要本机 Fluent 2024 R2、可用许可和匹配的 profile。先检查 `$env:AWP_ROOT242`。仅在当前终端补齐已确认的实际安装目录。SP0 用户须准备**本机生成**并核验的 profile，含 `api_tree/api_objects.json`、`v242/` 和 `profile-manifest.json`。setup 不会生成这些运行时代码。没有合格 profile 时停留在离线或只读路径。[兼容范围](docs/compatibility.md)列出了验证边界。

```powershell
$live = Join-Path $env:LOCALAPPDATA "omp-fluent\live.toml"
$profileDir = Join-Path $PWD ".omp\runtime\pyfluent-profiles\v242-sp0"
if (!(Test-Path $live)) {
    & $py -m omp_fluent_mcp.cli setup --config $live --workspace $workspace --ansys-root $env:AWP_ROOT242 --profile-dir $profileDir --policy strict --tool-profile core
}
& $py -m omp_fluent_mcp.cli doctor --config $live --target live --handshake
& $py -m pyfluent_mcp_compat.cli verify-profile --manifest "$profileDir\profile-manifest.json" --ansys-root $env:AWP_ROOT242
& $py -m omp_fluent_mcp.cli mcp-config --config $live --client claude --server pyfluent-compat
```

`setup` 默认合并更新现有配置：未显式传入的字段保留原值；`--dry-run` 只输出脱敏差异，不写文件也不创建目录；主动清空使用 `--clear license|dpf-python|workbench-python|pvpython|profile-manifest`，重新初始化使用 `--reset`。

上例针对 SP0，对其他服务包请使用匹配的目录。将生成的服务条目合并到仓库本机 `.mcp.json` 后，可在**源码版**中按需做一次空白探针。它会占用本机许可。无需打开任何已有工程。

```powershell
$probe = Join-Path $PWD ("projects\sandbox\runs\fluent-probe-" + (Get-Date -Format "MMdd-HHmmss"))
$env:OMP_LIVE_FLUENT = "1"
try { & $py scripts\live_mcp_smoke.py --cwd $probe --dimension 3 }
finally { Remove-Item Env:OMP_LIVE_FLUENT -ErrorAction SilentlyContinue }
```

检查 connect、session_status 和 disconnect。探针不要传 `--case`，该选项会进入写入测试。遇到错误先看[分层排错](docs/troubleshooting.md)。仅关闭自己启动的进程。

## 6 · 选择工作档和技能

主服务用 `--tool-profile minimal|core|meshing|solver|offline|post|research|full` 选择一个档位。工具以当次 `tools/list` 为准。`--policy standard` 适合轻量记录，`--policy strict --tool-profile full` 用于显式治理及签核工作。可见性不会授予写权限。

`offline-demo.zip` 不含技能；构建产物用户需另取同版本 `skills.zip`。按客户端技能目录约定完整复制所需 `skills/<name>/`，同时保留 SKILL.md 和 references。仓库内验证另有 `.omp/skills`，两者不要混装。[Prompt 示例](docs/prompts/README.md)覆盖首次检查、续算、后处理、恢复与交付。

## 7 · 首个可复核项目

本节同样要求源码 checkout；`offline-demo.zip` 不含 `projects/_template`。复制 `projects/_template` 到新的 `projects/<slug>`，在 project.json 里填工况和单位，将只读源文件放到 inputs。本例仅初始化记录并进行审计。空记录的校验会报告未完成项。

```powershell
$run = Join-Path $PWD ("projects\sandbox\runs\example-audit-" + (Get-Date -Format "MMdd-HHmmss"))
& $py -m omp_fluent_mcp.cli init-run --run-dir $run --mode audit --decision "inspect inputs" --policy-mode strict --with-reviews
& $py -m omp_fluent_mcp.cli validate-run $run --check-inputs
```

正式运行遵循[流程说明](docs/operations/workflow.md)。卸载时先停用本项目的客户端条目，再在专用环境执行 `& $py -m pip uninstall omp-fluent-mcp`。保留项目、证据和用户配置。

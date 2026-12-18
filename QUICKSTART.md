# 离线 Demo 快速开始（构建产物）

本文件随 `offline-demo.zip` 分发，只覆盖 wheel 安装、六项 Demo、doctor 握手、Codex 配置和第一条离线 Prompt。完整指南见[仓库最新指南](https://github.com/1liuyue/omp-fluent-mcp-skills/blob/main/INSTALL.md)；技能需另取同版本 `skills.zip`，`projects/_template` 和实时脚本需取源码。不要启动 Fluent。

## 1 · 安装 wheel 并解压 Demo

在放有 wheel、`offline-demo.zip` 和 `SHA256SUMS` 的新目录执行。先核对发布目录的 SHA256SUMS；ZIP 解压到当前目录，同名文件会被覆盖，建议始终使用新目录。

```powershell
py -3.12 -m venv .venv
$py = (Resolve-Path .\.venv\Scripts\python.exe).Path
& $py -c "import hashlib,pathlib; p=next(pathlib.Path('.').glob('omp_fluent_mcp-*.whl')); print(p.name, hashlib.sha256(p.read_bytes()).hexdigest())"
$wheel = Get-Item .\omp_fluent_mcp-*.whl
& $py -m pip install $wheel.FullName
& $py -m pip check
Expand-Archive .\offline-demo.zip -DestinationPath . -Force
```

无网络机器需自备适配本机的依赖 wheelhouse，并在安装命令加 `--no-index --find-links D:\wheelhouse`。本包不需要 Ansys、许可证或系统 Python。

## 2 · 六项离线 Demo

```powershell
& $py demo\verify.py
& $py demo\verify.py --server toolkit --record
& $py demo\verify.py --server compat
```

三次都应退出 0。圆管 Re 500、热阻 400 W；05 瞬态和 06 缺项按设计返回 `UNKNOWN`，不得当作失败或放行。细节见[六项案例说明](demo/README.md)。这些是解析参考和合成监控，不是 Fluent 求解或人工签核。

## 3 · 本机配置与 doctor 握手

已有配置时保留原文件，单独运行 doctor。`--allow-missing-ansys` 允许离线依赖环境完成配置。

```powershell
$cfg = Join-Path $env:LOCALAPPDATA "omp-fluent\offline.toml"
$workspace = Join-Path $PWD "projects"
New-Item -ItemType Directory -Force -Path $workspace | Out-Null
if (!(Test-Path $cfg)) {
    & $py -m omp_fluent_mcp.cli setup --config $cfg --workspace $workspace --allow-missing-ansys --tool-profile offline
}
& $py -m omp_fluent_mcp.cli doctor --config $cfg --target offline --server toolkit --handshake
```

确认 `mcp_handshake` 为 `OK`。握手只启动 MCP 服务并检查工具发现，不证明许可证可签出或求解器可启动。

## 4 · 接入 Codex 并发送首条离线 Prompt

```powershell
& $py -m omp_fluent_mcp.cli mcp-config --config $cfg --server toolkit --client codex
```

把输出中的 `[mcp_servers.omp-cfd-toolkit]` 合并到用户 `.codex/config.toml`，保留已有服务，避免重复声明。生成内容含本机绝对路径，迁移机器需重做，勿提交或贴到公共 Issue。重载客户端后粘贴：

> 只通过新配置的 toolkit 获取 tools/list。确认存在 cfd_preflight 后，调用 operating_scales。ρ=1000 kg/m³，速度 0.05 m/s，直径 0.01 m，动力黏度 0.001 Pa·s，面积 7.85398163397e-5 m²。返回 Re、单位和原始 action 名称。禁止连接 Fluent。若工具不可见就报告缺项。

## 5 · 边界与包外内容

`offline-demo.zip` 只包含本指南、`demo/`、`docs/gallery/`、`docs/prompts/` 与 [LICENSE](LICENSE)。相对链接目标均已随包校验；包外内容均指向仓库 `main` 的最新文档，不随 ZIP 分发：

- 实时主服务、持证空白连接、真实求解、回滚与正式交付：见[仓库最新指南](https://github.com/1liuyue/omp-fluent-mcp-skills/blob/main/INSTALL.md) 与[兼容性边界](https://github.com/1liuyue/omp-fluent-mcp-skills/blob/main/docs/compatibility.md)。
- 技能目录：另取同版本 `skills.zip`；不要只复制 `SKILL.md` 而丢掉 references。
- `projects/_template`、工作档契约与实时脚本：取源码 checkout 后按完整指南执行。

CI 绿灯不替代本机实测；本快速开始不验证 Codex 模型轮次、许可证签出或 Fluent 求解。

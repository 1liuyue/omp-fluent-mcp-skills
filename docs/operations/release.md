# 版本构建

开发包当前使用 0.3.0.dev0。正式发版前更新 pyproject.toml、源码版本回退和 CHANGELOG.md。先跑[开发检查](../../CONTRIBUTING.md)，在干净的 Windows 工作区执行以下命令。输出目录必须是新目录。

```powershell
$py = ".\.venv\Scripts\python.exe"
$wheelDir = Join-Path $env:TEMP ("omp-wheel-" + [guid]::NewGuid())
& $py -m pip wheel --no-deps --wheel-dir $wheelDir .\packages\omp-fluent-mcp
$wheel = Get-Item "$wheelDir\omp_fluent_mcp-*.whl"
& $py scripts\build_release.py --wheel $wheel.FullName --out "$wheelDir\assets"
```

发布资产含 wheel、可选 skills.zip、offline-demo.zip、安装指南、许可、版本说明和 SHA256SUMS。解压 Demo 后在独立环境安装 wheel，验证两种服务。请在发布说明中分别记录 Python、PyFluent、Fluent 服务包、已运行和未运行的检查。开发构建只作为 CI artifact，维护者核验后再决定是否创建标签和正式 Release。

## 独立持证探针

默认的 push 和 PR 只运行托管 Windows 作业。实机探针需从 main 手动触发 workflow_dispatch 并勾选 live。维护者需事先设置受保护环境 fluent-lab、受信 Windows 专用 runner 和 fluent-v242 标签，并配置环境变量 OMP_RUNNER_PYTHON、OMP_RUNNER_MCP_CONFIG 指向专用解释器和 runner 工作区之外的本机 JSON。建议将 runner 限制在受信工作流并配置环境审查。

运行前核对专用解释器、配置中服务版本和待验证提交。空白探针依赖真实许可，不加载算例。日志留在自管主机，未加入公开 artifact。使用隔离的临时 checkout，勿将用户正在使用的工作目录设置为 runner 工作区。

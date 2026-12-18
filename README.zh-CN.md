# OMP Fluent MCP 与 Skills

[English](README.md) · [安装与迁移](INSTALL.md) · [可复制的 Prompt](docs/prompts/README.md) · [文档索引](docs/README.md)

让 AI 客户端按可复核的步骤处理 CFD 任务。你可以在没有 Fluent 的电脑上检查离线数据和证据，在装有 Fluent 2024 R2 的电脑上预览设置差异、通过受控事务执行获准操作，再用监控和守恒记录解释结论。

**先看两个容易出错的场景。** 同一组烟道测点，算术平均为 3.0 m/s，按环带面积加权后为 2.5 m/s。另一组算例故意丢失最后一次速度残差，系统必须返回 `UNKNOWN`。这两处都是可执行断言。

![离线 MCP 验收回放](docs/gallery/acceptance.gif)

## 第一次运行

在 Windows PowerShell 中执行。需要 Git、Python 3.12 和首次安装依赖的网络连接。

```powershell
git clone https://github.com/1liuyue/omp-fluent-mcp-skills.git
Set-Location omp-fluent-mcp-skills
py -3.12 -m venv .venv
$py = ".\.venv\Scripts\python.exe"
& $py -m pip install -e ".\packages\omp-fluent-mcp"
& $py demo\verify.py --server toolkit --record
```

应看到六组结果、末两项 `UNKNOWN` 和本机 `verification.json` 的路径。退出码 0 表明结果符合示例预期。示例通过真实 stdio 服务，数值来自解析解、小型离散计算和合成序列。[阅读验收报告](docs/gallery/README.md)。

## 选一条工作路径

| 你的任务 | 使用方式 | 交付前检查 |
| --- | --- | --- |
| 只想体验 | toolkit 服务，复制[离线提示词](docs/prompts/README.md) | 先检查 tools/list |
| 核查已有结果 | compat 服务的 offline 档，配合 [fluent-data-offline](skills/fluent-data-offline/SKILL.md) | 输入身份、单位、场可用性和采样形状 |
| 设计新算例或续算 | [fluent-sim-flow](skills/fluent-sim-flow/SKILL.md) 和[控制流程](docs/operations/workflow.md) | 网格与物理尺度、授权、检查点、回读和预算 |
| 整理论文图 | 安装 `[figures]`，配合 [journal-figure](skills/journal-figure/SKILL.md) | 同量同色标、面板自审和机械验收 |
| Fluent 启动失败 | [排错清单](docs/troubleshooting.md) | 区分进程、版本、许可和传输问题 |

`packages/omp-fluent-mcp` 提供服务与工程算子。`skills/` 可以独立安装。`.omp/` 保存仓库内验证与审查流程。具体算例留在本机 `projects/<slug>/`。自动检查最高给出 `EVIDENCE-COMPLETE`，物理结论需要具名人工复核。

[兼容范围](docs/compatibility.md) · [性能基准](benchmarks/README.md) · [常见问题](docs/faq.md) · [贡献指南](CONTRIBUTING.md) · [路线图](ROADMAP.md) · [变更记录](CHANGELOG.md)

独立开源项目，采用 [MIT](LICENSE) 许可。商业求解器、许可证及用户数据由使用者自行准备。

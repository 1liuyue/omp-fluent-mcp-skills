# 贡献指南

从 [INSTALL.md](INSTALL.md) 安装源码版和 `[figures,test]`。提交一项有复现步骤的修改，并说明验证采用离线参考、模拟后端或实机。新算例用小型、可分发、有单位和独立预期值的输入。不要提交机器配置、商业算例或连接信息。

## 选择修改位置

| 改动 | 维护入口 | 联动检查 |
| --- | --- | --- |
| 工作流 | `omp_platform/workflow` 的纯算子与 actions.py | 复合 MCP 工具调用、反例、依赖图 |
| 实时服务 | `pyfluent_mcp_compat` 的 catalog、handler 和 backend | 预览、权限、回读、回滚和忙碌状态 |
| 工作流契约 | `.omp/skills/fluent-sim-flow/references` | gates、modes、steps、templates、validator-map 通过 sync_contracts.py --write 更新 wheel 副本 |
| 公开 Skill 调用示例 | `skills/*/references/workflow-examples.md` | 同步到 .omp 对应 examples，重放 scenarios.json |
| 工具清单 | 实测 strict/full 主服务 | 仅使用 scripts/verify_workspace.py --sync-tools 更新，复核依赖图和各档可见性 |

## 本地检查

```powershell
$py = ".\.venv\Scripts\python.exe"
& $py scripts\check_all.py --group static
& $py -m unittest discover -s tests
& $py -m unittest discover -s .omp/skills/fluent-sim-flow/tests
& $py -m unittest discover -s packages/omp-fluent-mcp/tests
& $py demo\verify.py --server toolkit
& $py demo\verify.py --server compat
& $py benchmarks\prompts\check.py
```

可选的带许可检查仅用于受信 Windows 主机。更改网格、物理或求解状态需另获授权。提交 PR 时附测试结果、跳过原因与兼容性影响。[版本构建](docs/operations/release.md)。

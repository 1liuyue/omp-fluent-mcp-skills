# 兼容性与验证范围

| 路径 | 环境 | 可以证明什么 |
| --- | --- | --- |
| CI 主线 | Windows、Python 3.12，依赖范围见 [pyproject.toml](../packages/omp-fluent-mcp/pyproject.toml) | 源码测试、构建、离线 stdio、技能示例回放 |
| 其他解释器 | 包元数据允许 3.13 和 3.14 | 尚未纳入当前 CI 主线 |
| 离线 | toolkit 或 compat 的 offline 档 | 无需 Fluent 许可证。出图另装 figures。DPF 和 Workbench 使用独立解释器 |
| 实时 | Fluent 2024 R2 / v242，产品版本 24.2 | 有许可的空白连接只验证会话。写入和回滚需要独立验证 |
| 旧服务包 | v242 SP0 低于项目采用的 SP05 支持基线 | 仅限本机验证的降级路径。只读验证不授予写权限。安装、API 树或版本变化后重新核验 |

[安装指南](../INSTALL.md)展示 profile 核验命令。仓库示例清单没有运行时效力，不得把示例重命名为本机清单。`tools/list` 是当前服务的实际能力。离线、实时、单元测试和人工签核的结果分开报告。

# Codex 调用 PyFluent-MCP

本文仅整理 Codex 调用 PyFluent-MCP 的公开示例，说明其工具链路、可复用操作序列和验证边界。官方示例与社区运行记录分别标注；本文未在本机复现实例。

## 1. 调用链与角色

```mermaid
flowchart LR
  A[Codex<br/>任务解析与工具编排] --> B[PyFluent-MCP<br/>MCP 工具层]
  B --> C[PyFluent<br/>Python API]
  C --> D[Fluent<br/>求解器与许可证]
```

| 组件 | 作用 |
| --- | --- |
| Codex | 将自然语言目标拆解为工具调用，汇总返回结果 |
| PyFluent-MCP | 通过 MCP 暴露连接、设置、求解和后处理工具 |
| PyFluent | 执行 Fluent 的 Python 接口 |
| Fluent | 承担网格、物理模型、离散、迭代和结果生成 |

Codex 的工具调用成功不等于数值收敛，也不等于物理结果正确。

## 2. 官方 PyFluent-MCP 示例

PyFluent-MCP 官方示例与客户端无关；Codex 可通过通用 stdio MCP 配置调用相同工具序列。

| 任务 | 典型工具序列 | 结果边界 |
| --- | --- | --- |
| 读取并概括算例 | `connect` → `summarize_setup`；离线读取用 `inspect_saved_case` | 获得当前设置摘要，不代表设置合理 |
| 检查网格 | `mesh_quality` | 获取偏斜率、正交质量等指标，是否达标仍需工程判据 |
| 修改入口速度 | `list_named_objects` → `get_state` → `create_run` / `request_permission_grant` → `apply_cfd_transaction` → `get_state` | 改前确认对象和当前值，改后读回；失败按回滚证明处理 |
| 查询未知设置路径 | `find_api` → `get_help` | 可在未启动 Fluent 时查 schema，不能据此证明运行时路径可写 |
| 对比两个文件 | `compare_files` | 返回声明的差异摘要，不应凭自然语言猜测未返回的差异 |

其中，边界条件修改的核心顺序是：

```text
确认对象 → 读取当前状态 → 绑定 run / Workflow Step / Permission Grant → 校验代码 → 执行最小改动 → 读回结果
```

公开 `run_code` 入口已禁用：调用会在接触求解器前返回 `run_code_disabled`，并指向
`apply_cfd_transaction`。事务必须声明 `run_dir`、`step_id`、`capability`、
`patch_code`、`idempotency_key` 以及 `expected_readback` 或 `verification_probe`；
成功回执包含 Evidence Store locator、checkpoint 身份和 manifest 注册信息。

## 3. 公开的 Codex + Fluent 案例

公开记录：
https://note.com/sunny_frozen/n/nc90c7a72472c

该记录为作者报告，不是官方兼容性声明。其操作流程为：

1. 正常启动 Fluent 并确认许可证；
2. 在 Fluent 中启用 Web Server，生成连接信息；
3. 在同一台 Windows、同一用户上下文中启动 PyFluent-MCP；
4. 由 Codex 连接已启动的 Fluent 会话；
5. 读取 elbow 算例，报告 17,822 个单元、91,581 个面、66,417 个节点；
6. 初始化并执行 5 次稳态迭代；
7. 生成速度云图、入口流线并保存 HDF5 case/data。

作者报告的功能结果包括：连续性残差由 `1.0000e+00` 降至 `5.5343e-01`；共生成 207 条流线，其中 204 条到达出口。

该案例只能证明“连接—读取—初始化—有限迭代—后处理—保存”的功能链路。5 次迭代不能证明收敛；几何建模、网格生成、边界条件设计、网格无关性和实验验证均未由该案例证明。作者还报告了从 MCP 冷启动 Fluent 时的许可证初始化不稳定，因此采用先启动 Fluent、再由 Codex 附着的方式。

## 4. 科学使用边界

Codex 适合承担：

- 工具调用编排、设置查询和结果汇总；
- 只读算例检查与后处理任务；
- 受限的单变量修改和短程功能测试。

以下结论不能仅由 Codex 的自然语言摘要推出：

- “残差下降”即“数值收敛”；
- “工具返回成功”即“物理模型正确”；
- “生成云图”即“结果已验证”；
- “保存了 case/data”即“算例可复现”。

正式结论至少应核对残差与监测量、质量守恒、物理量级、输入设置、输出文件和图像。公开案例中的运行结果应标为“作者报告”，未复现实验的内容不得标为“已验证”。

## 参考

- PyFluent 官方文档：https://fluent.docs.pyansys.com/version/stable/
- PyFluent-MCP 官方示例：https://fluent-mcp.docs.pyansys.com/version/stable/examples/usage_examples.html
- Codex MCP 配置说明：https://learn.chatgpt.com/docs/extend/mcp.md
- Codex + Fluent 公开案例：https://note.com/sunny_frozen/n/nc90c7a72472c

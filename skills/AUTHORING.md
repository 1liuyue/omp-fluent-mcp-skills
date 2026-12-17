# 为 `omp-fluent-mcp` 编写自己的 Skill

`omp-fluent-mcp` 与 skill 完全解耦：你可以不装官方 skill 直接用 MCP，也可以按自己的工程习惯编写专属 skill。

## 1. MCP 已经机械保证的 4 条底线（Skill 不用重复写，也绕不过）

无论你的 skill 怎么写，MCP 服务端都会强制执行：
1. **源文件只读**：源几何、网格、`.cas.h5`/`.dat.h5` 不可被覆盖，所有产出落在独立运行目录。
2. **受控写入**：公开 `run_code` 默认禁用，所有 Fluent 写操作必须经 `apply_cfd_transaction`（自动执行检查点 → 写入 → 读回 → 失败回滚）。
3. **诚实数据**：缺失字段、空数组、`NaN`/`Inf` 永不记为 `0` 或成功。
4. **会话所有权**：仅关闭本服务创建的会话（`disconnect`），不强杀外部 Fluent 进程，不泄露 `server-info` 口令。

## 2. 常用 MCP 工具族速查（`core` 默认配置，约 27 个工具）

| 任务 | 推荐 MCP 工具 |
| --- | --- |
| 连接与状态 | `connect`、`disconnect`、`session_status`、`solver_status`、`summarize_setup` |
| API 与设置发现 | `search_api`、`settings_outline`、`describe_path`、`get_state`、`validate_code` |
| 网格与切换 | `meshing_status`、`mesh_quality`、`switch_to_solver` |
| 场数据、监测与守恒 | `get_field_data`、`compute_field_reduction`、`get_monitors`、`interrupt_solver`、`compute_flux_balance`、`compute_boundary_flux` |
| 零许可离线读取与出图 | `inspect_saved_case`、`audit_step_geometry`、`audit_mesh_h5`、`render_case_figure` |
| 复合工程审计 | `cfd_preflight`、`cfd_audit_run`、`cfd_audit_figure` |
| 受控求解器修改 | `apply_cfd_transaction` |

> **异步 30 秒规则**：客户端工具调用 30 秒超时；长操作运行中只轮询 `session_status`（看 `operation=` 与 `state=`），其他求解器工具会返回 `operation_in_progress`。

需要查看完整门禁或契约细则时，让 Agent 读取 MCP 资源即可，无需复制到 skill 里：
- `omp://policy`（当前策略 `standard`/`strict` 与工具档位 `core`/`full`）
- `omp://docs/gates`、`omp://docs/modes`、`omp://docs/steps`、`omp://docs/templates`
- `fluent://pitfalls/catalog`

## 3. 快速创建一个自定义 Skill

1. 复制 `skills/templates/my-fluent-workflow/` 为你的目录（例如 `my-skills/heat-exchanger-cfd/`）。
2. 修改 `SKILL.md` 顶部的 `name` 和 `description`（写清楚何时触发）。
3. 只写你自己的**领域约定**：物理模型偏好、网格尺寸规范、监测面命名、验收阈值、交付图件清单。
4. 参考独立示例 [examples/quick-check/SKILL.md](examples/quick-check/SKILL.md)（完全不依赖 `fluent-sim-flow`）。

## 4. 在客户端挂载自己的 Skill 目录

- **Antigravity**：在项目的 `.agents/skills.json` 里添加你的 skill 目录路径（可与官方 `skills/` 并存）：
  ```json
  { "entries": [{ "path": "path/to/my-skills" }] }
  ```
- **Claude Code / OMP**：将你的 skill 文件夹放进 `.claude/skills/` 或用户级 `~/.claude/skills/`。
- **自定义策略**：日常探索保持 `standard` + `core`；需要正式签核交付时运行 `omp-fluent mcp-config --policy strict --tool-profile full`。

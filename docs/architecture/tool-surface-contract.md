# 分层 MCP 工具面契约（v4.2）

- **对外统一命名**：PyPI 包 `omp-fluent-mcp` · MCP 配置键与 CLI `omp-fluent` · MCP stdio 入口 `omp-pyfluent-mcp`。
- **三方清单单源一致**（+ 第 4 方黑盒核对）：
  1. `src/pyfluent_mcp_compat/catalog.py`（唯一手工维护的 dataclass 元数据真源）
  2. `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json`（由 `scripts/check_tool_surface.py --sync` 自动生成）
  3. `docs/architecture/tool-dependency-graph.json`（由 `scripts/check_tool_surface.py --sync` 自动生成）
  4. 运行时黑盒校验：实时 MCP `tools/list === expected-tools.json`

## 两条硬铁律

1. **100% 纯注解（Annotation-Pure）**：绝不把只读与写/删动作混在同一工具名下；每个工具具有纯粹的 MCP `readOnlyHint` / `destructiveHint`。
2. **扁平 Schema + 稳定 `tools/list`**：29 个工具采用扁平参数（避免复杂 `oneOf` 判别联合），`tools/list` 保持稳定（~6–7k Token）。

## L0–L5 会话隔离与路由规则

- **`session_id` 来源**：`stdio` 传输在 `initialize` 握手生成 `stdio-<pid>-<8hex>`（Streamable HTTP 复用 `Mcp-Session-Id`），写入 `state.db` 的 `session_layers(session_id, run_id, active_layer, updated_utc)` 表。
- **只读跨层自由**：所有 `[R]` 只读工具在任意层均可调用。
- **写操作严格按层门禁**：所有 `[W]/[A]/[D]` 工具按 `(session_id, run_id)` 当前层 + 带外激活的 `Permission Grant` 校验，越层返回 `layer_blocked` + `suggested_layer`；`cfd_transaction` 在 `L2 (mesh)` 禁改求解器 BC/迭代。

工具清单详见 [rebuild-v3-optimal-plan.md](../rebuild/rebuild-v3-optimal-plan.md) §8.1。

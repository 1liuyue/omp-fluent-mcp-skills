# L0–L5 分层 MCP 路由与会话隔离（`references/layered-mcp.md`）

1. **稳定 29 工具面**：`tools/list` 全程稳定不变；只读 `[R]` 与会话控制 `[C]` 跨层随时可用，写入 `[W]`/鉴权 `[A]`/删除 `[D]` 按 `(session_id, run_id)` 当前层严格校验。
2. **层级切换**：调用 `set_workflow_phase(run_dir=..., layer="frame"|"mesh"|"solve"|"post"|"deliver")` 切换当前会话层，不影响其他并发客户端会话。
3. **作用域隔离**：`cfd_transaction` 在 `L2 (mesh)` 仅允许 `patch_scope="mesh"`，禁止在网格层误改求解器边界或迭代步数。

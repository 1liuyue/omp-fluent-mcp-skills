---
name: ansys-license-recovery
description: 恢复本机 Windows ANSYS/FlexNet 本地许可使 Fluent 成功签出；仅以功能签出探针 PROBE_PASS 为准，不设 HashMismatch 阻断门禁。
---

# ansys-license-recovery

## When to use

- Fluent 启动或 `connect` 失败并出现 `ansyslmd` 退出、`-95`、`Invalid host`、服务在线但无法签出功能许可等症状。

## When not to use

- 仅执行离线几何/网格/后处理审计（无需许可，请使用 `fluent-data-offline`）。
- Fluent 启动失败属于系统 DLL 加载错误（如 Windows `WinError 623`）或缺失可执行文件（应先排查系统环境而非修改许可服务）。

## Available MCP capabilities

- `env_probe` `[R]`、`solve_monitor` `[R]`、`memory_query` `[R]`

## Execution workflow

1. **只读端点发现**：检查环境变量 `ANSYSLMD_LICENSE_FILE`、本机 FlexNet 服务状态与 `lmutil lmstat` 输出（绝不把原始口令或敏感主机端点写入仓库或公开日志）。
2. **区分故障根因**：核对是服务未启动、`ansyslmd` 进程退出、端口被占用还是主机名解析异常。
3. **最小可逆恢复**：仅对已确认异常的本地许可服务执行最小重启或配置核对，不改动无关系统组件。
4. **有超时功能签出探针**：运行带超时的 Fluent 功能签出探针；**以功能签出通过 `PROBE_PASS` 作为唯一许可就绪判据**。

## Failure handling

- **严禁设置 `HashMismatch` 阻断门禁**：如实留存原始诊断记录（不伪报完整性通过），但只要功能签出 `PROBE_PASS` 即判定许可就绪；若探针超时或签出失败，明确输出失败阶段与原始错误码并停止盲目重试。

## Completion criteria

- 本机 Fluent 功能签出探针返回 `PROBE_PASS`，且无敏感许可端点泄漏到仓库文件。

## Example tool calls

```mcp-tool-example
env_probe()
```

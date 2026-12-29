---
name: ansys-license-recovery
description: 诊断本机 Windows ANSYS/FlexNet 许可服务或 Fluent 功能签出失败，按请求最小恢复或只解释签出回执。许可就绪只认 PROBE_PASS。不能因 SP0 Profile 漂移、缺 DLL、单纯离线检查或软件许可证文字而触发修复。
---

# ansys-license-recovery

## When to use

本机功能签出失败、`ansyslmd` 退出、FlexNet `-95`、`Invalid host` 或要求解释许可探针。由主会话先分清只解释、只查状态、验证签出和修复。

## When not to use

缺可执行文件、DLL 异常（如 `WinError 623`）、`profile verify` 或 `tool_surface_contract` 漂移属于环境或资格问题，用 `fluent-sim-flow`。不得据此改许可服务。纯离线数据工作不探测签出。

## Execution workflow

1. 只解释已有回执就停止在解释。需查本机才用 `env_probe()`、本机服务状态与 `lmutil lmstat` 定位服务、厂商守护进程、端口或名称解析问题。脱敏后记录，不输出原始端点、环境变量值或口令。
2. 明确要求修复且已定位本机故障，才做可逆的最小修复。只读、不准启动或不准动服务时守住相应边界。不动远端、无关进程、许可文件或授权内容。
3. 需要功能验证且任务允许才做一次有界 `omp-fluent doctor --check-license`；归属已有 Run 时加 `--run-dir <Run>`。这会启动 Fluent、签出并占用资源，不是零许可命令。普通 `doctor` 和服务在线都不能证明签出。

## Failure handling

签出失败、探针超时、退出未证分别报阶段、错误码和限制，不盲重试。缺实际探针就报就绪未证。`HashMismatch` 留原记录，不伪造通过，不作许可阻断门禁。

## Completion criteria

仅 `license_probe.status=PROBE_PASS` 说明此次许可就绪；不证明主机资格、终解、物理或资源结算。即使许可通过，Profile 失配也不能沿用旧 SP0 资格；反之亦然。未要求仿真就不启动后续求解。

## Example tool calls

```mcp-tool-example
env_probe()
```

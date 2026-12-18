---
name: ansys-license-recovery
description: 恢复本机 Windows ANSYS/FlexNet 许可，使 Fluent 2024 R2 (v242) 实际签出许可证。用于 checkout 失败、ansyslmd 退出、Invalid host、-95、服务在线但不可签出；覆盖本地端点发现、授权最小恢复与有超时的 Fluent 探针。
---

# ANSYS 许可证恢复（Windows 本地 FlexNet）

完成标准是一次**有超时的 Fluent 探针**实际签出并归还目标许可后正常退出；服务 `Running`、vendor daemon `UP`、MCP 握手或截图都不能替代。功能恢复与完整性/合规性分别报告。

## 适用能力

- Windows 本机 Ansys License Manager / FlexNet，本地端点为 `1055@localhost`；
- 已安装 Ansys 2024 R2 (`v242`) 与可执行 `lmutil.exe`（可先跑 `omp-fluent doctor` 确认安装路径）；
- 用户已授权对应的 reread、服务或提权动作。

`<Shared_Web_License_Server>` 是本地 vendor daemon 未就绪时 Fluent 的占位符。看到它就从 `1055@localhost` 做 Discover 和 Classify。`lmreread`、`lmstat` 和探针都只用这个端点，不连接、不重配远程许可服务器。

## 证据目录与输出边界

- 优先写入调用方传入的 `$RecoveryDir`；未传入时写入 `$env:OMP_FLUENT_WORKSPACE\license-recovery-<MMDD-HHmm>\`（若未设置则写入系统临时目录之外的用户工作区），绝不写入源文件目录，也不在证据中回显许可密钥或 `server-info` 口令。
- 返回三态状态：`PROBE_PASS`（`functional_recovery=true`）、`BLOCKED`（`functional_recovery=false`）、`UNKNOWN`（`functional_recovery=null`），并单列 `integrity_compliance`、分类分支、证据目录和探针事实。探针不授权加载 case、初始化或迭代。

## 安全边界

- 许可文件和二进制只读；恢复仅通过官方管理动作（`lmreread` / 官方服务重启），不修补二进制、不改许可内容。
- 提权、服务启动/重启、系统配置和防复发动作必须先说明影响并取得授权。
- 只终止本次探针创建的进程树；保留其他 Fluent/FlexNet 进程。
- 每个动作后读回状态；一次恢复动作失败后重新分类，不循环重试。
- Host ID 不匹配、entitlement 不存在或完整性/合规阻塞时停止并说明正式修复路径。

## 闭环

1. **Discover** — 确认适用条件后读取 [windows-local-flexnet.md](references/windows-local-flexnet.md)，动态探测 `AWP_ROOT242`、`lmutil.exe`、服务名、端口、vendor、`fluent.exe` 与日志路径。
   **完成：** 路径均存在且 `inventory.json` 不含许可密钥内容。
2. **Observe** — 保存完整 `lmstat`、服务/进程/日志尾部/Host ID 比对与二进制签名基线，保留原始 checkout 错误。
3. **Classify** — 机器分类为 `ONLINE | DAEMON_EXITED | SERVICE_DOWN | HOSTID_MISMATCH | UNKNOWN`。
4. **Recover** — 执行该分支允许的最小动作；`lmreread` 只用于 `DAEMON_EXITED`，服务重启需明确授权。
5. **Probe** — 双精度、1 核、无 GUI（`3ddp -g -t1`）、不读 case、不初始化、不迭代、限时 120 秒，超时清理本次探针进程树。
6. **Return** — 输出 `PROBE_PASS | BLOCKED | UNKNOWN`、功能恢复状态、完整性/合规状态与证据路径。

## Reference loading

| File | Read when | Owns |
| --- | --- | --- |
| [windows-local-flexnet.md](references/windows-local-flexnet.md) | 适用条件成立后 | Windows 本地动态发现、分类、恢复、120 s 有超时探针 |
| [recurrence.md](references/recurrence.md) | 复发、Host ID/完整性异常、UNKNOWN、服务动作或防复发 | 常见根因排查、完整性检查与需授权防复发方案 |

## Tested requests and boundaries

Read [workflow examples](references/workflow-examples.md) for executable calls. Check the current tool schema and return UNKNOWN for missing evidence. A read-only request never authorizes a live write. Escalate out-of-scope operations instead of silently changing modes.

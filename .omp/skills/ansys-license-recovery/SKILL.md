---
name: ansys-license-recovery
description: 恢复本机 Windows ANSYS/FlexNet 许可，使 Fluent 实际签出许可证。用于 checkout 失败、ansyslmd 退出、Invalid host、-95、服务在线但不可签出；覆盖本地端点发现、授权最小恢复与有超时的 Fluent 探针。
---

# ANSYS 许可证恢复

完成标准是一次**有超时的 Fluent 探针**实际签出并归还目标许可后正常退出；服务 `Running`、vendor daemon `UP`、MCP 握手或截图都不能替代。功能恢复与完整性/合规性分别报告。

## 适用能力

- Windows；
- 本机 Ansys License Manager/FlexNet，端点固定为 `1055@localhost`；
- 可执行 `lmutil`；
- 用户已授权对应的 reread、服务或提权动作。

`<Shared_Web_License_Server>` 是本地 vendor daemon 未就绪时 Fluent 的占位符。看到它就从 `1055@localhost` 做 Discover 和 Classify。`lmreread`、`lmstat` 和探针都只用这个端点。不连接、不重配远程许可服务器。

## 组合接口

可独立触发，也可由 Fluent 流程在 Environment 门禁失败时调用。父流程传入目标版本/可执行文件、脱敏 checkout 错误、端点、父 run id、恢复目录和授权边界；不得传入或回显许可密钥、server-info 密码。恢复目录遵循 `<case>-<task>-<MMDD-HHmm>`；未传入时用 `$ProjectSlug` 新建 `projects/<slug>/runs/<ProjectSlug>-license-<MMDD-HHmm>/`，同名冲突改用秒级时间。不得写入工作区根目录 `runs/`。

返回：

- `PROBE_PASS`：`functional_recovery=true`；父流程重新进入 Preflight；
- `BLOCKED`：`functional_recovery=false`；
- `UNKNOWN`：`functional_recovery=null`。

同时返回独立的 `integrity_compliance`、分类分支、证据目录和探针事实。探针不授权加载 case、初始化或迭代。

## 安全边界

- 许可文件和二进制只读；恢复通过官方管理动作，不修补二进制、不改许可内容。
- 提权、服务启动/重启、系统配置和防复发动作必须先说明影响并取得授权。
- 只终止本次探针创建的进程树；保留其他 Fluent/FlexNet 进程。
- 每个动作后读回状态；一次恢复动作失败后重新分类，不循环重试。
- Host ID 不匹配、entitlement 不存在或完整性/合规阻塞时停止并说明正式修复路径。

## 闭环

1. **Discover** — 先确认「适用能力」条件成立，再读取 `references/windows-local-flexnet.md`，发现安装、`lmutil`、服务、端点、vendor、目标 Fluent 和日志。
   **完成：** capability 条件成立，`inventory.json` 已写且无许可内容。
2. **Observe** — 保存完整 `lmstat`，读取服务/vendor/log/Host ID/签名状态，保留原始 checkout 错误。  
   **完成：** 服务、daemon、Host ID、目标 feature 和完整性均有证据。
3. **Classify** — `ONLINE | DAEMON_EXITED | SERVICE_DOWN | HOSTID_MISMATCH | UNKNOWN`。  
   **完成：** 一个分支由机器分类器产生，未凭印象选择。
4. **Recover** — 采取该分支允许的最小动作；`lmreread` 只用于 daemon 退出，服务动作需授权。  
   **完成：** 重新分类为 ONLINE，或明确 BLOCKED/UNKNOWN。
5. **Probe** — 双精度、1 核、无 GUI、不读 case、不初始化、不迭代；使用有限超时。  
   **完成：** 退出码、transcript、目标 feature `OUT/IN`、可用数和探针进程清理全部通过。
6. **Return** — 写功能恢复、完整性/合规、根因是否消除、证据路径及父流程转换。  
   **完成：** `PROBE_PASS | BLOCKED | UNKNOWN` 与布尔/null 语义一致。

## Reference loading

| File | Read when | Owns |
|---|---|---|
| `references/windows-local-flexnet.md` | capability 条件成立后 | Windows 本地发现、分类、恢复、有限超时探针 |
| `references/recurrence.md` | 复发、Host ID/完整性异常、UNKNOWN、服务动作或防复发 | 历史证据、根因收敛、授权性系统修复 |

## Self-check

修改后运行 `python tests/run-tests.py`；`--live` 会执行真实许可探针，仅在需要且已授权时使用。

See [tested offline calls](examples/workflow-examples.md) when the client needs concrete request examples.

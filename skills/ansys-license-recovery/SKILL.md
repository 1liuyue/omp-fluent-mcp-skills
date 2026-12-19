---
name: ansys-license-recovery
description: 恢复本机 Windows ANSYS/FlexNet 本地许可，使 Fluent 实际签出许可证。用于 checkout 失败、ansyslmd 退出、Invalid host、-95、服务在线但不可签出；支持本地端点发现、跨机动态路径、最小恢复与有超时的 Fluent 探针。
---

# ANSYS 许可证恢复

完成标准是一次**有超时的 Fluent 探针**实际签出并归还目标许可后正常退出；服务 `Running`、vendor daemon `UP`、`lmstat`、MCP 握手或截图都不能替代。功能恢复与完整性/合规性分别报告。

## 适用能力

- Windows；
- 本机 Ansys License Manager/FlexNet 本地许可，端点固定为 `1055@localhost`；
- 可执行 `lmutil`；
- 用户已授权对应的 reread、服务或提权动作。

`<Shared_Web_License_Server>` 是本地 vendor daemon 未就绪时 Fluent 的占位符。看到它就从 `1055@localhost` 做 Discover 和 Classify。`lmreread`、`lmstat` 和探针都只用这个端点。不连接、不重配远程许可服务器。

所有安装根目录、版本目录、服务名、许可文件、日志和适配器均在运行时发现，不写死机器名、Host ID、MAC、盘符、Fluent 版本或服务显示名。调用方可传入 `$AnsysRoot`、`$FluentExe`、`$TargetVersion`、`$TargetFeature`、`$LicenseFile`、`$LicenseLog` 覆盖发现结果；未传入时使用动态发现。多安装根或版本时记录 `RootAmbiguous`/`RootSelection`，有目标版本时按 `$TargetVersion` 匹配。

## 组合接口

可独立触发，也可由 Fluent 流程在 Environment 门禁失败时调用。父流程传入目标版本/可执行文件、脱敏 checkout 错误、端点、父 run id、恢复目录和授权边界；不得传入或回显许可密钥、server-info 密码。恢复目录遵循 `<case>-<task>-<MMDD-HHmm>`；未传入时用 `$ProjectSlug` 新建 `projects/<slug>/runs/<ProjectSlug>-license-<MMDD-HHmm>/`，同名冲突改用秒级时间。不得写入工作区根目录 `runs/`。

返回：

- `PROBE_PASS`：`functional_recovery=true`；父流程重新进入 Preflight；
- `BLOCKED`：`functional_recovery=false`；
- `UNKNOWN`：`functional_recovery=null`。

同时返回独立的 `integrity_compliance`、分类分支、`diagnosis`、端点/端口校验、Host ID 启动枚举证据、适配器映射、探针事实和证据目录。`PROBE_PASS` 只表示功能恢复；当 `integrity_compliance=RISK` 时，父流程仍应按完整性门禁处理，探针不授权加载 case、初始化或迭代。

## 安全边界

- 许可文件和二进制只读；不修补、不替换、不改写许可内容。
- 提权、服务启动/重启、系统配置和防复发动作必须先说明影响并取得授权。
- 只终止本次探针创建的进程树；保留其他 Fluent/FlexNet 进程。
- 每个动作后读回状态；一次恢复动作失败后重新分类，不循环重试。
- Host ID 当前不匹配、本地端点/端口不合法或 entitlement 缺失时停止并报告证据。
- 完整性异常只记录状态、哈希与签名主体，不能在证据中写入许可密钥或 feature 内容；保持原文件不变，单列为未解决风险。

## 闭环

1. **Discover** — 先确认「适用能力」条件成立，再读取 `references/windows-local-flexnet.md` 并先运行其中的 Helper functions 块，动态发现本地安装根、`lmutil`、本地许可文件、服务、端口、vendor、目标 Fluent 和日志；核对许可端口必须为 `1055`。
   **完成：** capability 条件成立，`inventory.json` 已写且无许可内容。
2. **Observe** — 保存完整 `lmstat`，采集服务/监听端口、进程、适配器 MAC 映射、Host ID 与启动日志枚举列表、服务启动类型和最近系统事件；读取签名状态。保留原始 checkout 错误。
   **完成：** 服务、daemon、当前 Host ID、启动时枚举列表、目标 feature 和完整性均有证据。
3. **Classify** — 机器分类为 `ONLINE | DAEMON_EXITED | SERVICE_DOWN | HOSTID_MISMATCH | UNKNOWN`，并给出 `diagnosis`（例如当前匹配但启动枚举缺少绑定 ID 时为 `STARTUP_HOSTID_ENUMERATION_GAP`；当前不匹配但绑定出现在启动日志/SLOG 枚举列表时为 `HOSTID_TYPE_UNSUPPORTED`；端点无效/许可歧义时为 `ENDPOINT_CONFIG_MISMATCH`）。
   **完成：** 一个分支由机器分类器产生，未凭印象选择。
4. **Recover** — 采取该分支允许的最小动作；`lmreread` 只用于 daemon 退出，且要求当前 Host ID 匹配、端点合法；`lmutil` 调用使用有限超时，服务动作需授权。
   **完成：** 重新分类为 ONLINE，或明确 BLOCKED/UNKNOWN。
5. **Probe** — 仅在 `ONLINE` 且端点合法时执行；双精度、1 核、无 GUI、不读 case、不初始化、不迭代；使用有限超时与可靠退出码捕获；超时只清理本次探针进程树。
   **完成：** 退出码、stderr、transcript 完整性、目标 feature `OUT/IN`、可用数和探针进程清理全部通过。
6. **Return** — 写功能恢复、完整性/合规、根因是否消除、诊断字段（含 `ServiceAmbiguous`、`LogParseStatus`、`HostidEvidenceComplete`、`LmstatEvidenceOk`）、证据路径及父流程转换。
   **完成：** `PROBE_PASS | BLOCKED | UNKNOWN` 与布尔/null 语义一致。

## Reference loading

| File | Read when | Owns |
|---|---|---|
| `references/windows-local-flexnet.md` | capability 条件成立后 | Windows 本地动态发现、分类、恢复、有限超时探针 |
| `references/recurrence.md` | 复发、Host ID/完整性异常、UNKNOWN、服务动作或防复发 | 历史证据、根因收敛、授权性本地防复发 |

## Tested requests and boundaries

Read [workflow examples](references/workflow-examples.md) for executable calls. Check the current tool schema and return UNKNOWN for missing evidence. A read-only request never authorizes a live write. Escalate out-of-scope operations instead of silently changing modes. Repo verification copy: `.omp/skills/ansys-license-recovery/tests/run-tests.py` (`--live` only with explicit authorization).

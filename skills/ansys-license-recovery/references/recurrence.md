# 复发、根因与历史证据

仅在复发、Host ID/完整性异常、`UNKNOWN`、服务动作或防复发时读取，或用户问「为什么又坏了」「怎么防复发」时读取。分类分支名以 `SKILL.md` 步骤 3 为准。

## 已确认的复发事实

- 2026-10-28 与 2026-10-29 连续两次同一故障：主服务 `ANSYS, Inc. License Manager CVD` 为 `Running`，`lmstat` 报 `ansyslmd: Network connect to THIS_HOST failed. (-95,378)`，日志含 `No valid hostids` / `Invalid host` 与 `Disabling 100 licenses from feature ...`。
- 两次都用 `lmutil lmreread -c 1055@localhost -vendor ansyslmd` 恢复，`lmstat` 随即显示 `ansyslmd: UP v11.19.4`，两次 Fluent 2024 R1 探针都成功签出并退出。
- `lmhostid -ether` 当时为 `<HOSTID_REDACTED>`，与许可文件 `SERVER` 行绑定值一致；因此「Host ID 不匹配」不是那两次退出的直接原因。
- **根因未在记录中解决**：重载只是恢复了已退出的守护进程。另有「许可程序数字签名校验未通过」的观察，未修复。
- 2026-11-13 第三次同样故障（同一主机 `<HOST_REDACTED>`，v242 / Fluent 2024 R2）：`lmgrd` UP v11.19.5、`ansyslmd: Network connect to THIS_HOST failed. (-95,378)`、日志 `No valid hostids, exiting` / `ansyslmd exited with status 25 (Invalid host)`；`lmhostid -ether` 仍与 `SERVER localhost <HOSTID_REDACTED> 1055` 一致。`lmreread` 再次恢复；Fluent 2024 R2 探针签出/归还 `cfd_base`、`cfd_solve_level1`、`cfd_solve_level2` 并退出码 0。
- 完整性实测（2026-11-13，只读）：`lmutil.exe`、`lmgrd.exe` 签名 `Valid`；`Shared Files\Licensing\winx64\ansyslmd.exe` 为 `HashMismatch`。许可文件头部含非官方发行标识。二者均未改动，作为未解决风险保留事实。
- 2026-12-19 第四次同样故障（v242 / Fluent 2024 R2）：09:29:36 系统 `SessionUnlock`；09:29:53 `ansyslmd` 日志报 `Wrong hostid on SERVER line`，当时枚举列表包含若干 Bluetooth / Wi-Fi Direct 等适配器的 Host ID（`<HOSTID_LIST_REDACTED>`），但缺少许可 `SERVER` 行绑定的 WLAN Host ID；09:31:53 `No valid hostids, exiting`，09:31:58 `ansyslmd exited with status 25 (Invalid host)`。当前 `lmhostid -ether` 与 `SERVER` 行一致，服务为 `AUTO_START (DELAYED)`。一次 `lmreread` 后 `ansyslmd: UP v11.19.5`，Fluent 探针 `PROBE_PASS`；`ansyslmd.exe` 仍为 `HashMismatch`，未改动。
- 若 `lmhostid -ether` 当前不匹配，但 `license.log` 的启动枚举列表或 `@ansyslmd-SLOG@` 的 `HostID of the License Server` 包含 `SERVER` 绑定值，按 `HOSTID_TYPE_UNSUPPORTED` 记录为 `UNKNOWN`，不直接判为 `HOSTID_MISMATCH`；需要确认绑定是否使用非 Ethernet Host ID。
- 该记录中桌面「此电脑」图标的排查与本 skill 无关。

## 候选原因（除历史 SLOG 外均未在记录中证实）

| 候选 | 支持证据 | 核对方式 |
|---|---|---|
| 开机/唤醒/解锁时网络栈或网卡未就绪，`ansyslmd` 启动窗口内枚举不到绑定 Host ID，超时退出且不重试 | 错误为 `Wrong hostid on SERVER line` / `Invalid host`；服务可能为 Auto 或 Auto (Delayed)；故障时刻附近有 `SessionUnlock` / 网卡驱动事件 | 对比 `license.log` 启动时间与系统启动/解锁/网卡事件；保存启动日志枚举列表；核对 `lmhostid -ether` 与 `SERVER` 行 |
| 物理网卡被禁用、休眠、MAC 变化、多网卡或虚拟网卡干扰 | `Invalid host` / `No valid hostids`；启动枚举列表含其它适配器或虚拟适配器而不含绑定值 | `Get-NetAdapter -IncludeHidden`、`Get-CimInstance Win32_NetworkAdapter`；把启动枚举列表与当前适配器 MAC 逐项比对 |
| 主机名解析 / hosts / DNS / VPN 干扰 | `THIS_HOST` 连接失败 | `Resolve-DnsName $env:COMPUTERNAME`、`ping $env:COMPUTERNAME`、hosts 文件 |
| Windows 快速启动、服务启动顺序、防火墙、残留 `lmgrd` 进程 | 故障跨重启复现 | `powercfg /a`、服务依赖关系、`Get-NetTCPConnection -State Listen`、`Get-Process` |
| 许可二进制完整性异常 | 记录中 `HashMismatch` | 只读执行 `Get-AuthenticodeSignature` 并记录状态；不改动文件 |

## 根因收敛证据（2026-11-13 与 2026-12-19）

`lmreread` 后 `license.log` 的 `@ansyslmd-SLOG@` 段落给出了可核对的事实：

- `HostID node-locked in license file: <HOSTID_REDACTED>`
- `HostID of the License Server: "<HOSTID_LIST_REDACTED>"` — 绑定值**在**服务器枚举到的 hostid 列表里。
- `Number of VD restarts since LS startup: 0` — vendor daemon 退出后不会自愈。
- `Is FlexNet Licensing Service installed and compatible: No`；`FlexNet Licensing Service Version: 11.19.2.0` 而 `VD Version: v11.19.5.0`。
- 故障序列：05:12:26 起 `Disabling 100 licenses from feature ...`（逐条禁用全部 feature），05:14:26 `No valid hostids, exiting`，05:14:31 `ansyslmd exited with status 25 (Invalid host)`；约 2 分钟后放弃。
- 14:32:25 重载后，同一份许可文件、同一个 Host ID 立刻可用。
- 2026-12-19 的直接证据：当前绑定值存在，而启动时 `ansyslmd` 使用的枚举列表不含绑定值；所以 `-95` 来自 vendor daemon 已退出，`lmgrd` 只保持 `1055` 监听而不自动重启它。

**收敛结论**（仍属推断，未做受控时序实验）：许可文件与 Host ID 绑定本身在故障时刻并不一定错误；更可能是**启动/唤醒/解锁时网络栈或网卡尚未就绪**，`ansyslmd` 在启动窗口内枚举不到有效 hostid，超时退出且不重试。这与「服务 Auto / Auto (Delayed)」和 `-95` (`Network connect to THIS_HOST failed`) 一致，也解释了为什么每次手动 `lmreread` 都有效。FlexNet Licensing Service 与 VD 版本不匹配是并存的次要疑点。

核对方式：在下一次故障发生后、**重载之前**，先运行 `lmutil lmhostid -ether` 与 `Get-NetAdapter -IncludeHidden`，保存 `license.log` 的启动段（`Wrong hostid on SERVER line` 的 `hostid is "..."` 列表）和系统启动/解锁事件；与重载后的列表逐项比对。若故障时的列表不含许可 `SERVER` 行绑定值，而当前枚举包含它，则时序假设基本成立。

## 排查纪律

遵循 `SKILL.md` 的安全边界、单次改动、状态读回与步骤 5 探针复验要求。所有机器上的根、路径、服务名、版本、Host ID 和适配器均由运行时发现；不把某台机器的盘符、MAC、主机名、服务显示名或版本写进脚本。先运行 Helper functions 块；`lmutil` 调用统一通过 `Invoke-LmUtil` 设置有限超时，超时只终止本次子进程，不循环重试。缺失或不可读的日志记录为 `LOG_MISSING`/`LOG_READ_FAILED`，相关字段保持 `UNKNOWN` 或 `null`，不能推断为正常。多个本地许可服务时记录 `ServiceAmbiguous`，并结合 `1055` 监听进程 PID 校验 `ServiceMatchesListener`。

## 防复发（需授权，默认不执行）

以下改动会修改系统配置，**必须先说明影响、取得用户明确决定**；执行纪律遵循 `SKILL.md`，skill 本身不自动执行。先读取实际服务的 `sc qc`：若已是 `AUTO_START (DELAYED)`，不要再把“延迟启动”列为新增措施。

| 选项 | 改动 | 影响 |
|---|---|---|
| 延迟启动 | `Set-Service -Name $SERVICE -StartupType AutomaticDelayedStart`（提权） | 仅在服务尚非延迟自动启动时适用；开机后延后启动许可服务，等网络栈就绪；开机初期短暂无法签出 |
| 登录/网络就绪看门狗 | 计划任务在登录/网络就绪后执行一次 `lmreread`（提权） | 每次登录重载一次；不改服务、不改许可文件 |
| 适配器就绪检查 | 启动前确认绑定 Host ID 对应的本地适配器已启用并完成枚举（只读检查；若改为由系统等待则仍需授权） | 不改变许可内容；避免在网卡尚未就绪时启动 vendor daemon |

优先顺序：先确认启动时绑定适配器是否已就绪，再决定是否需要看门狗；任何一项执行后都要把「前后状态 + 探针结果」存入 `$runDir`，并在跨重启/唤醒后复查是否复发。不要修补二进制或改写许可文件。

## 完整性异常

```powershell
Get-AuthenticodeSignature -LiteralPath $LMUTIL | Select-Object Status,StatusMessage,SignerCertificate
# 同法检查 lmgrd.exe、ansyslmd.exe；只读记录路径、状态、签名主体与 SHA-256
```

签名异常时保持二进制与许可文件原样，不替换、不修补、不改写。完整性检查在 `SKILL.md` 步骤 2 作为只读基线执行并写入 `$runDir\integrity.json`：`HashMismatch` 等异常标记为 `integrity_compliance=RISK`，与功能恢复结论分开报告，必须写明「功能性恢复 ≠ 许可完整/合规」；异常文件状态记录在证据中，parent 门禁再决定是否阻断。**签名异常本身不阻断 `lmreread` 功能性恢复**（`lmreread` 不触碰这些文件），也不得据功能性结论宣称许可完整。

## 服务重启（`lmreread` 无效时）

影响：会短暂中断本机其它 Ansys 许可会话。执行前确认没有正在运行的求解，说明影响并取得决定；先存服务状态。

```powershell
if (-not (Get-Command Invoke-LmUtil -ErrorAction SilentlyContinue)) { throw 'Run the Helper functions block first so Invoke-LmUtil is defined.' }
Get-Service -Name $SERVICE | Select-Object Name,Status,StartType | ConvertTo-Json |
  Set-Content -LiteralPath (Join-Path $runDir 'service-before.json') -Encoding utf8
Restart-Service -Name $SERVICE -Force        # 需提权
Start-Sleep -Seconds 10
(Invoke-LmUtil -LmUtil $LMUTIL -LmArgs ("lmstat -a -c " + $PORT) -TimeoutSeconds 60).Output  # 回到 SKILL.md 步骤 2
```

仍为 DOWN 时检查 `license.log` 的时间戳与错误；不循环重启。

## 历史实测值（路径形状参考，不是硬编码）

| 项 | 典型 Windows 安装路径形状参考 |
|---|---|
| ANSYS 根 | `<ANSYS_ROOT>`（运行时由 `AWP_ROOT*` / 标准安装位置/调用方输入发现） |
| lmutil | `<ANSYS_ROOT>\Shared Files\fnp\winx64\lmutil.exe`（也可能在 `Shared Files` 其它子目录） |
| 许可文件 | `<ANSYS_ROOT>\Shared Files\Licensing\license_files\ansyslmd.lic` |
| 日志 | `C:\ProgramData\AnsysLmd\license.log`（可能随 ProgramData/服务配置变化） |
| 服务 | `ANSYS, Inc. License Manager CVD`（按 `lmgrd.exe` 路径/显示名模式发现，不固定全名） |
| 端口 / vendor | `1055@localhost` / `ansyslmd` |
| Fluent | `<ANSYS_ROOT>\v*\fluent\ntbin\win64\fluent.exe`（版本按安装内容发现） |
| feature 样例 | `cfd_base`、`acfd_fluent`、`fluent`、`acfd`、`cfd_hsf` |

一切路径与版本以本次动态探测或调用方输入为准；不依赖 `AWP_ROOT242`。

## 证据清单

`$runDir` 内至少保留：`inventory.json`、`lmstat.txt`（整份）、`service.json`、`sc-qc.txt`、`processes.json`、`port-1055-listeners.json`、`lmhostid.txt`、`adapters.json`、`host-environment.json`、`license-log-relevant.txt`（及适用时的 `license-startup-diagnostic.txt`）、`integrity.json`、`classification.json`、`lmreread.txt`、`lmstat-after-reread.txt`、`license-log-post-reread.txt`、探针 journal、`fluent-check.out/.err`、`.trn`、`probe-result.json`、本次结论与「根因未解决」标记。

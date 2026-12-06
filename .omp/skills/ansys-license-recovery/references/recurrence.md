# 复发、根因与历史证据

仅在 `SKILL.md` 步骤 3 走到「复发 / Host ID 不匹配 / 完整性异常 / 未知错误」分支，或用户问「为什么又坏了」「怎么防复发」时读取。

## 已确认的复发事实

- 2026-10-28 与 2026-10-29 连续两次同一故障：主服务 `ANSYS, Inc. License Manager CVD` 为 `Running`，`lmstat` 报 `ansyslmd: Network connect to THIS_HOST failed. (-95,378)`，日志含 `No valid hostids` / `Invalid host` 与 `Disabling 100 licenses from feature ...`。
- 两次都用 `lmutil lmreread -c 1055@localhost -vendor ansyslmd` 恢复，`lmstat` 随即显示 `ansyslmd: UP v11.19.4`，两次 Fluent 2024 R1 探针都成功签出并退出。
- `lmhostid -ether` 当时为 `401c83a0d4cb`，与许可文件 `SERVER` 行绑定值一致；因此「Host ID 不匹配」不是那两次退出的直接原因。
- **根因未在记录中解决**：重载只是恢复了已退出的守护进程。另有「许可程序数字签名校验未通过」的观察，未修复。
- 2026-11-13 第三次同样故障（同一主机 `WIN-J50JJKC13JJ`，v242 / Fluent 2024 R2）：`lmgrd` UP v11.19.5、`ansyslmd: Network connect to THIS_HOST failed. (-95,378)`、日志 `No valid hostids, exiting` / `ansyslmd exited with status 25 (Invalid host)`；`lmhostid -ether` 仍为 `401c83a0d4cb`，与 `SERVER localhost 401c83a0d4cb 1055` 一致。`lmreread` 再次恢复；Fluent 2024 R2 探针签出/归还 `cfd_base`、`cfd_solve_level1`、`cfd_solve_level2` 并退出码 0。
- 完整性实测（2026-11-13，只读）：`lmutil.exe`、`lmgrd.exe` 签名 `Valid`；`Shared Files\Licensing\winx64\ansyslmd.exe` 为 `HashMismatch`。许可文件头部含非官方发行标识。二者均未改动，需通过官方安装程序与正式许可解决。
- 该记录中桌面「此电脑」图标的排查与本 skill 无关。

## 候选原因（均未在记录中证实）

| 候选 | 支持证据 | 核对方式 |
|---|---|---|
| 开机/唤醒时网络栈或主机名未就绪，`ansyslmd` 启动失败且不重试 | 错误为 `Network connect to THIS_HOST failed`；服务为 Auto | 对比 `license.log` 故障时间戳与系统启动/网络事件；检查服务启动类型 |
| 物理网卡被禁用、MAC 变化、多网卡（记录中有内核调试网卡与 WAN Miniport）导致 hostid 漂移 | `Invalid host` / `No valid hostids` | `Get-NetAdapter -IncludeHidden`、`Get-CimInstance Win32_NetworkAdapter`；`lmhostid -ether` 与 `SERVER` 行逐字比对 |
| 主机名解析 / hosts / DNS / VPN 干扰 | `THIS_HOST` 连接失败 | `Resolve-DnsName $env:COMPUTERNAME`、`ping $env:COMPUTERNAME`、hosts 文件 |
| Windows 快速启动、服务启动顺序、防火墙、残留 `lmgrd` 进程 | 故障跨重启复现 | `powercfg /a`、服务依赖关系、`Get-NetTCPConnection -State Listen`、`Get-Process` |
| 许可二进制完整性异常 | 记录中数字签名校验未通过 | 见下节 |

## 根因收敛证据（2026-11-13 新增）

`lmreread` 后 `license.log` 的 `@ansyslmd-SLOG@` 段落给出了可核对的事实：

- `HostID node-locked in license file: 401c83a0d4cb`
- `HostID of the License Server: "401c83a0d4cf 421c83a0d4cb 006020524153 fe7220524153 fe0320524153 401c83a0d4cc 401c83a0d4cb"` — 绑定值**在**服务器枚举到的 hostid 列表里。
- `Number of VD restarts since LS startup: 0` — vendor daemon 退出后不会自愈。
- `Is FlexNet Licensing Service installed and compatible: No`；`FlexNet Licensing Service Version: 11.19.2.0` 而 `VD Version: v11.19.5.0`。
- 故障序列：05:12:26 起 `Disabling 100 licenses from feature ...`（逐条禁用全部 feature），05:14:26 `No valid hostids, exiting`，05:14:31 `ansyslmd exited with status 25 (Invalid host)`；约 2 分钟后放弃。
- 14:32:25 重载后，同一份许可文件、同一个 Host ID 立刻可用。

**收敛结论**（仍属推断，未做开机时序实验）：许可文件与 Host ID 绑定本身没问题；更可能是**开机/唤醒时网络栈或网卡尚未就绪**，`ansyslmd` 在启动窗口内枚举不到有效 hostid，超时退出且不重试。这与「服务 Automatic」和 `-95` (`Network connect to THIS_HOST failed`) 一致，也解释了为什么每次手动 `lmreread` 都有效。FlexNet Licensing Service 与 VD 版本不匹配（11.19.2 vs 11.19.5）是并存的次要疑点。

核对方式：在下一次故障发生后、**重载之前**，先跑 `lmutil lmhostid -ether` 与 `Get-NetAdapter -IncludeHidden`，并保存 `license.log` 的 `SLOG` Host Info 段；与重载后的列表逐字比对。若故障时的列表不含 `401c83a0d4cb`，时序假设基本成立。

## 排查纪律

每次只改一处；改前把当前值存 `$runDir`；改后读回同一路径；用 `SKILL.md` 步骤 5 的探针复验。一次改动不成功先回到步骤 2 重新读状态，不堆叠未验证的修改。记录原始错误与已完成范围。

## 防复发（需授权，默认不执行）

以下改动会修改系统配置，**必须先说明影响、取得用户明确决定**，且一次只做一处、改前存状态、改后用 `SKILL.md` 步骤 5 探针复验。skill 本身不自动执行。

| 选项 | 改动 | 影响 |
|---|---|---|
| 延迟启动 | `Set-Service -Name $SERVICE -StartupType AutomaticDelayedStart`（提权） | 开机后延后启动许可服务，等网络栈就绪；开机初期短暂无法签出 |
| 登录看门狗 | 计划任务在登录/网络就绪时执行 `lmreread`（提权） | 每次登录重载一次；不改服务、不改许可文件 |
| 官方修复 | 用 Ansys 官方安装程序修复/重装 License Manager 并换用正式许可文件 | 同时解决 `ansyslmd.exe` `HashMismatch` 与许可文件非官方标识；需有效许可 |

优先顺序：先做官方修复（消除完整性与合规风险），再看是否仍需延迟启动或看门狗。任何一项执行后都要把「前后状态 + 探针结果」存入 `$runDir`，并在跨重启后复查是否复发。

## 完整性异常

```powershell
Get-AuthenticodeSignature -LiteralPath $LMUTIL | Select-Object Status,StatusMessage,SignerCertificate
# 同法检查 lmgrd.exe、ansyslmd.exe
```

签名异常时保持二进制与许可文件原样，用 Ansys 官方安装程序修复/重装 License Manager；不替换或修补二进制，不改许可文件内容来绕过校验。完整性检查已在 `SKILL.md` 步骤 2 作为只读基线执行并写入 `$runDir\integrity.json`；签名异常**不阻断**功能性恢复（`lmreread` 不触碰二者），但必须在报告里单列为未解决风险、写明「功能性恢复 ≠ 许可完整/合规」。记录状态、路径与安装包版本；修复后重新走 `SKILL.md` 全流程。

## 服务重启（`lmreread` 无效时）

影响：会短暂中断本机其它 Ansys 许可会话。执行前确认没有正在运行的求解，说明影响并取得决定；先存服务状态。

```powershell
Get-Service -Name $SERVICE | Select-Object Name,Status,StartType | ConvertTo-Json |
  Set-Content -LiteralPath (Join-Path $runDir 'service-before.json') -Encoding utf8
Restart-Service -Name $SERVICE -Force        # 需提权
Start-Sleep -Seconds 10
& $LMUTIL lmstat -a -c $PORT                 # 回到 SKILL.md 步骤 2
```

仍为 DOWN 时检查 `license.log` 的时间戳与错误；不循环重启。

## 历史实测值（同一主机、不同版本；仅作路径形状参考）

| 项 | 2026-10-28/29 记录值（v241） |
|---|---|
| ANSYS 根 | `D:\Program Files\ANSYS Inc` |
| lmutil | `D:\Program Files\ANSYS Inc\Shared Files\fnp\winx64\lmutil.exe`（`Licensing\winx64` 下没有） |
| 许可文件 | `D:\Program Files\ANSYS Inc\Shared Files\Licensing\license_files\ansyslmd.lic` |
| 日志 | `C:\ProgramData\AnsysLmd\license.log` |
| 服务 | `ANSYS, Inc. License Manager CVD`（Auto, Running）、`ANSYSLicensingTomcat` |
| 端口 / vendor | `1055@localhost` / `ansyslmd`（v11.19.4，Flexera 1989-2023） |
| Fluent | `D:\Program Files\ANSYS Inc\v241\fluent\ntbin\win64\fluent.exe`（2024 R1） |
| 主机名 / Host ID | `WIN-J50JJKC13JJ` / `401c83a0d4cb` |
| feature 样例 | `cfd_base`、`acfd_fluent`、`fluent`、`acfd`、`cfd_hsf` |

2026-11-13 实测本机同时装有 v242（`AWP_ROOT242=D:\Program Files\ANSYS Inc\v242`，Fluent 2024 R2）；本表 v241 是记录中当时使用的版本。本项目 `AGENTS.md` 的目标是 **2024 R2 / v242**；一切以本次探测为准。

## 证据清单

`$runDir` 内至少保留：`inventory.json`、`lmstat.txt`（整份）、服务 / 日志尾部 / `lmhostid` 与 Host ID 比对输出、`integrity.json`、`BRANCH` 判定、改动前后的状态文件、`lmreread` 原始输出、探针 journal、`fluent-check.out/.err`、`.trn`、四项验收输出、版本与端口、本次结论与「根因未解决」标记。

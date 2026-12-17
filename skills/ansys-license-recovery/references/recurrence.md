# 复发排查、完整性检查与防复发方案

仅在复发、Host ID/完整性异常、`UNKNOWN`、需要重启服务或讨论防复发时读取。分类分支名以 `SKILL.md` 为准。

## 典型复发模式：服务 Running 但 `ansyslmd` 退出（`-95` / `Invalid host`）

常见现象：
- Windows 服务 `ANSYS, Inc. License Manager CVD` 为 `Running`，`lmgrd` 在线，但 `lmstat` 报 `ansyslmd: Network connect to THIS_HOST failed. (-95,378)`；
- `license.log` 出现 `No valid hostids, exiting` / `ansyslmd exited with status 25 (Invalid host)`，且 `Number of VD restarts since LS startup: 0`（vendor daemon 退出后不会自动重启）；
- 但此时手工核对 `lmutil lmhostid -ether` 与许可文件 `SERVER` 行的 Host ID 一致，执行 `lmutil lmreread -c 1055@localhost -vendor ansyslmd` 后立即恢复。

## 候选根因与核对方式

| 候选原因 | 典型信号 | 只读核对方式 |
| --- | --- | --- |
| 开机/唤醒时网络栈或网卡未就绪，`ansyslmd` 启动窗口内枚举不到有效 Host ID | 服务为 `Automatic`，日志在开机后 ~2 分钟放弃退出 | 对比 `license.log` 故障时间与系统启动事件；故障后重载前执行 `lmutil lmhostid -ether` 并与 `SLOG` Host Info 比对 |
| 物理网卡被禁用、休眠、MAC 变化或虚拟网卡干扰 | `Invalid host` / `No valid hostids` | `Get-NetAdapter -IncludeHidden`；核对 `lmhostid -ether` 与 `SERVER` 行 |
| 主机名解析 / hosts / VPN 干扰 | `Network connect to THIS_HOST failed` | `Resolve-DnsName $env:COMPUTERNAME`、`ping $env:COMPUTERNAME`、检查 `hosts` |
| Windows 快速启动、防火墙或残留 `lmgrd` 进程 | 跨重启复现 | `powercfg /a`、`Get-NetTCPConnection -State Listen`、`Get-Process` |
| 许可程序签名或 FlexNet 版本不匹配 | 数字签名异常或 FlexNet Service 与 VD 版本不一致 | 执行下节只读完整性检查 |

## 只读完整性检查

```powershell
Get-AuthenticodeSignature -LiteralPath $LMUTIL | Select-Object Status,StatusMessage,SignerCertificate
# 同法检查 lmgrd.exe、ansyslmd.exe
```

签名异常时保持二进制与许可文件原样，通过 Ansys 官方安装程序修复/重装 License Manager 并使用正式许可；严禁修补二进制或改写许可文件。签名异常**不阻断** `lmreread` 功能性恢复，但必须在结果中单列为未解决风险并写明「功能性恢复 ≠ 许可完整/合规」。

## 防复发选项（均会修改系统配置，必须先说明影响并获授权）

| 选项 | 改动 | 影响 |
| --- | --- | --- |
| 延迟启动 | `Set-Service -Name $SERVICE -StartupType AutomaticDelayedStart`（提权） | 开机后延后启动许可服务以等待网络栈就绪；刚开机片刻无法签出 |
| 登录重载任务 | 计划任务在登录/网络就绪后执行一次 `lmreread`（提权） | 不改服务与许可文件；每次登录触发一次重载 |
| 官方修复 | 用 Ansys 官方安装程序修复/重装 License Manager | 消除二进制完整性或服务版本不匹配风险 |

## 服务重启（仅当 `lmreread` 无效且获得授权时）

执行前确认本机无正在运行的求解任务，先保存服务状态，再重启并回到 `SKILL.md` 步骤 2 重新观测（不循环重启）：

```powershell
Get-Service -Name $SERVICE | Select-Object Name,Status,StartType | ConvertTo-Json |
  Set-Content -LiteralPath (Join-Path $runDir 'service-before.json') -Encoding utf8
Restart-Service -Name $SERVICE -Force        # 需提权
Start-Sleep -Seconds 10
& $LMUTIL lmstat -a -c $PORT
```

## 证据清单

`$runDir` 内至少保留：`inventory.json`、`lmstat.txt`、服务/进程/日志尾部/`lmhostid` 比对输出、`integrity.json`、分类分支、改动前后状态、`lmreread` 原始输出、探针 journal、`fluent-check.out/.err`、`.trn` 以及本次功能恢复与完整性结论。

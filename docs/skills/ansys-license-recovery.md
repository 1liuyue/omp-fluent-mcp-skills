# Skill 详解：`ansys-license-recovery`（本机许可排障与恢复）

[← 上一个：journal-figure](journal-figure.md) · [返回 Skills 技能中心](README.md) · [查看原始 SKILL.md](../../skills/ansys-license-recovery/SKILL.md)

`ansys-license-recovery` 专门用于排查和恢复 **Windows 本机 ANSYS / FlexNet 许可服务故障**，让 Fluent 能重新正常签出许可，同时严守“最小可逆改动、不泄露敏感端点、以真实签出探针为唯一判据”的工程原则。

---

## 一、什么时候该用 / 不该用

- **适用场景**：
  - Fluent 启动或 `connect` 失败，报错出现 `ansyslmd` 进程退出、错误码 `-95`、`Invalid host`，或者许可服务显示在线但实际无法签出功能许可。
- **不适用场景**：
  - 只需要做离线几何/网格/结果复核 → 不需要许可，直接用 [`fluent-data-offline`](fluent-data-offline.md)。
  - Fluent 启动报系统 DLL 加载失败（如 Windows `WinError 623`）或找不到可执行文件 → 属于系统环境问题，不应改动许可服务。

---

## 二、核心工作流程与两条硬原则

1. **只读端点发现**：检查环境变量 `ANSYSLMD_LICENSE_FILE`、本机 FlexNet 服务状态与 `lmutil lmstat` 输出。
2. **区分故障根因**：定位究竟是服务未启动、`ansyslmd` 异常退出、端口冲突还是主机名解析故障。
3. **最小可逆恢复**：仅对已确认异常的本地许可服务做最小重启或核对，绝不改动无关系统组件。
4. **有界功能签出探针**：在任务允许时执行 `omp-fluent doctor --check-license`，属于既有 Run 时加 `--run-dir <Run>`。此命令会启动 Fluent、占用许可和资源。普通 `doctor`、`env_probe` 和服务在线都不证明许可就绪。只解释已有回执时不再启动程序。

`profile verify` 仅报告 `tool_surface_contract` 漂移也不能沿用旧 SP0 资格。保留锁和诊断，等待新的资格证据；不因此修许可。即使许可已证就绪，也不等于主机资格已证。

**两条平台硬原则**：
- **唯一就绪判据是 `PROBE_PASS`**：绝不设 `HashMismatch` 阻断门禁（如实留存诊断日志，只要功能签出返回 `PROBE_PASS` 即判定就绪）。
- **零敏感泄露**：绝不把原始许可服务器地址、端口或口令写入仓库文件或公开日志。

---

## 三、给用户的典型自然语言触发 Prompt

```text
我本机的 Fluent 无法启动或签出许可，报错现象是【简要描述报错或错误码，例如 -95 / ansyslmd 退出，不要粘贴敏感服务器地址或密钥】。
请使用 ansys-license-recovery 技能帮我排障：
1. 先做只读诊断，区分是 FlexNet 服务未启动、ansyslmd 进程退出、端口占用还是主机名解析异常。
2. 向我解释根因和最小可逆恢复方案，等我确认后再执行最小修复，不要动无关系统设置。
3. 修复后运行带超时的 Fluent 功能签出探针，以返回 PROBE_PASS 作为唯一许可就绪判据（不设 HashMismatch 阻断门禁）。
4. 全程绝不把任何原始许可端点或敏感信息写入仓库文件。
```

# Skills 技能中心（详细介绍与使用指南）

[中文首页](../../README.zh-CN.md) · [安装指南](../getting-started/README.md) · [使用指南](../usage/README.md) · [通用 Prompt 库](../prompts/README.md) · [记忆库](../../memory/README.md) · [Demo 演示](../../demo/README.md)

在 OMP Fluent 中，**Skill（技能）**是写给 AI 助手的“资深 CFD 工程师操作规程”。它把什么时候该调用哪个 MCP 工具、哪些物理与统计红线绝对不能踩、遇到异常怎么停机保护现场，全部封装成了标准作业流程。

用户不需要记代码——**你只需在提问时自然描述任务（或顺手点名某个 Skill 名称）**，支持 MCP Skills 的客户端就会自动加载对应规程。

---

## 四大面向用户的核心 Skill

| Skill 名称 | 一句话定位 | 是否需要 Fluent 许可 | 适用场景与详细指南 |
| --- | --- | --- | --- |
| **`fluent-sim-flow`** | 全流程 CFD 仿真总编排（L0–L5） | 规划/预检零许可；实算需 Fluent 24.2 SP0 | 新建仿真、几何与网格、冻结规格、受控求解、三网格 GCI 与多负荷参数研究。[查看详情与使用指南 →](fluent-sim-flow.md) |
| **`fluent-data-offline`** | 零许可离线数据巡检与独立复算 | **完全不需要** | 审阅第三方 `.cas.h5`/`.dat.h5`、STEP/网格离线审计、分片合并读场、守恒与测点误差对账。[查看详情与使用指南 →](fluent-data-offline.md) |
| **`journal-figure`** | 期刊投稿级论文出图与四轮目视质检 | 离线重绘/审图不需要 | 单栏/双栏排版、平滑云图与原始统计保真、矢量 PDF/600 dpi PNG 导出、图注与色标审查。[查看详情与使用指南 →](journal-figure.md) |
| **`ansys-license-recovery`** | 本机 Windows ANSYS/FlexNet 许可排障与恢复 | 本机已装 ANSYS 许可服务 | 解决 `ansyslmd` 退出、`-95`、`Invalid host` 等签出故障，以 `PROBE_PASS` 为唯一就绪判据。[查看详情与使用指南 →](ansys-license-recovery.md) |

---

## 四个 Skill 如何分工协作？

```mermaid
flowchart LR
    L["许可异常？<br/>ansys-license-recovery"] -. "PROBE_PASS 恢复" .-> F
    F["完整仿真编排<br/>fluent-sim-flow<br/>(L0–L5 全流程)"] --> P["论文级出图与质检<br/>journal-figure"]
    O["零许可离线复核<br/>fluent-data-offline<br/>(只读审计第三方文件)"] --> P
```

- **只读不启动 Fluent**：只要你想看已有 `.cas.h5`/`.dat.h5` 或复算第三方结论，直接走 `fluent-data-offline`。
- **要跑新算例或续算**：走 `fluent-sim-flow`，它会自动按 L0→L5 分层推进并在需要时联动 `journal-figure`。
- **已经算完了只想出投稿图**：直接点名 `journal-figure`，绝不误触发重算。
- **Fluent 连不上或签不出许可**：先走 `ansys-license-recovery`，拿到 `PROBE_PASS` 后再回到主流程。

---

## 如何在日常对话中调用 Skill？

1. **自动触发（推荐）**：只要你的 AI 客户端已按[安装指南 · 接入 AI 客户端](../getting-started/02-connect-ai-client.md)接入 `omp-fluent`，日常直接用自然语言说明任务即可，AI 会按技能清单（`.agents/skills.json`）自动匹配。
2. **显式点名（更稳妥）**：在提问开头加一句即可锁定目标技能，例如：
   - *“请使用 `fluent-sim-flow` 帮我规划这次弯管压降仿真……”*
   - *“请使用 `fluent-data-offline` 只读复核这组第三方 Case/Data……”*
   - *“请使用 `journal-figure` 按双栏 180 mm 帮我出图……”*
   - *“请使用 `ansys-license-recovery` 诊断本机 Fluent 许可签出失败……”*
3. **非 Skills 自动发现客户端**：如果你的客户端暂不支持自动读取 MCP Skills，只需在对话里补一句“先阅读仓库 `skills/<技能名>/SKILL.md` 再执行”即可。

---

<details>
<summary>开发者参考：2 个内部维护校验 Skill（仅用于仓库开发与回归测试）</summary>

仓库在 `.omp/skills/` 下另设 2 个内部维护技能，不向普通用户日常任务暴露：

- [`verify-pyfluent-compat`](../../.omp/skills/verify-pyfluent-compat/SKILL.md)：校验 29 工具 MCP 表面四方一致、L0–L5 纯注解隔离与 Fluent 24.2 SP0 Profile 锁定。
- [`verify-recovery-safety`](../../.omp/skills/verify-recovery-safety/SKILL.md)：形式化复核恢复状态机（`RecoveryStateMachine`）的 5 类硬边界停机、单变量约束与预算上限。

</details>

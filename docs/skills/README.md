# Skills 技能中心（详细介绍与使用指南）

[首页](../../README.md) · [安装指南](../getting-started/README.md) · [使用指南](../usage/README.md) · [通用 Prompt 库](../prompts/README.md) · [记忆库](../../memory/README.md) · [Demo 演示](../../demo/README.md)

用自然语言说明要解决的问题、可用资料和停止点。Skill 提供操作规程，Agent 作工程判断，Memory 提供有适用范围的建议。权限、预算、来源、数值评价和证据发布由 Python 强制执行；加载技能不授予权限。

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

按**最终交付物**选主入口，独立的附加任务才选辅助技能。例如先核查原始监测再出投稿图，以 `journal-figure` 为主、`fluent-data-offline` 为辅。只复核旧结论，就算提到网格或报告，也不进入实算流程。与 CFD 无关的请求无需加载这四个技能。

- `cfd-planner` 只读，交冻结建议，不写项目或 Run。实际冻结、任务控制和发布由 `cfd-runner` 与受控应用承担。用户要求执行时直接按范围推进，不预开会话、不等待常规批准。
- `cfd-reviewer` 独立只读，按原始依据复核，不代签。单纯巡检、快速出图由主会话处理。跨项目资料须由用户明确指定。
- 仅本机功能签出故障或相应许可诊断才走许可入口。SP0 锁漂移、DLL 异常不是修许可的依据。必要的 `mesh-check`、`reopen-check`、`doctor --check-license` 会启动 Fluent、消耗许可，不能用于零许可要求。

---

## 如何在日常对话中调用 Skill？

1. **按需发现**：按[安装指南](../getting-started/02-connect-ai-client.md)连接 `omp-fluent`。支持 Skills 的客户端可发现四个入口，再按任务加载引用；是否自动选用取决于客户端。普通客户端仍可调用相同的 28 个工具并读取公开资源。仓库以 `skills/` 为正文来源，`.agents/skills.json` 只做索引。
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

- [`verify-pyfluent-compat`](../../.omp/skills/verify-pyfluent-compat/SKILL.md)：校验 28 工具 MCP 表面四方一致、L0–L5 纯注解隔离与 Fluent 24.2 SP0 Profile 锁定。
- [`verify-recovery-safety`](../../.omp/skills/verify-recovery-safety/SKILL.md)：离线回归恢复状态机的硬边界、单变量、预算和经验提取。

</details>

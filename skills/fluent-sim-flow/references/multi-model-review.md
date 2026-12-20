# 轻量多模型角色审查（`references/multi-model-review.md`）

按任务风险轻量调度，避免无谓消耗上下文与 Token：

| 风险等级 | 典型场景 | 调度链路 |
| --- | --- | --- |
| 低风险 | 离线巡检、文档维护、单图复绘 | 主会话直接完成（0 额外代理） |
| 只读复核 | 复核已有结果、仅审图 | 仅派 `cfd-reviewer`（只读磁盘证据） |
| 常规仿真 | 标准新算例、续算 | `cfd-planner` → `cfd-runner` → `cfd-reviewer` |
| 高风险交付 | 改网格、物理模型、边界条件、正式交付 | `cfd-planner` → `cfd-reviewer`（预审）→ `cfd-runner` → `cfd-reviewer`（全新上下文异质终审） |

角色模型在 `.omp/config.yml` 配置（如 Planner=Gemini、Runner=DeepSeek、Reviewer=GPT，可自由替换），回退链严禁跨入审查模型族。

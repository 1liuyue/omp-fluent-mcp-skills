# Multi-Model Alternating Simulation Review Agents (`.omp/agents/`)

本目录定义面向 Fluent 仿真的 5 个隔离上下文 OMP Subagent，实现 `pre-checker → generator → runner ↔ corrector → final-reviewer` 的多模型交替审查与留存闭环。

## 角色与模型绑定

- **完整 5 阶段隔离审查**（默认用于正式对外交付、高风险物理/网格变更或争议复盘）：`pre-checker → generator → runner ↔ corrector → final-reviewer`。
- **2 阶段快轨（Fast Track）**（适用于常规 `setup` / `resume` / 参数微调）：合并只读准备为 **Plan-Propose**（单次探针 + `validate_code`），再由 `cfd-runner` 走 `apply_cfd_transaction` 执行并由终审核验收据（**Execute-Audit**），仍强制保留 `cfd-runner` 唯一写权限与 `decision_audit_trail.md` 留痕。

各 agent 的 `model` 引用 [项目角色映射](../config.yml)，`thinking-level` 在各 agent 内设置。CFD 角色不依赖全局模型槽位，也不继承其默认回退链。修改后对新启动的子会话生效。交接中的 `actor.model_id` 记录实际运行模型；若无法确认实际模型或终审与生成／执行落到同一模型，不得称为跨模型独立终审。

| Agent | 模型与推理档位 | Fluent 会话权限 | 交接输出 |
| --- | --- | --- | --- |
| `cfd-pre-checker` | GPT-6.1-sol · `high` | 只读探针，禁 `run_code` | `reviews/01-precheck-handoff.{json,md}` |
| `cfd-generator` | Xiaomi MiMo V2.6 Pro · `high` | 只读 API 发现 + `validate_code` | `reviews/02-proposal-handoff.{json,md}` |
| `cfd-runner` | Xiaomi MiMo V2.6 Pro · `medium` | **唯一独占** `connect`/`run_code`/`disconnect` | `reviews/03-execution-r{k}-handoff.{json,md}` |
| `cfd-corrector` | GPT-6.1-sol · `xhigh` | 只读证据 + `validate_code` | `reviews/04-correction-r{k}-handoff.{json,md}` |
| `cfd-final-reviewer` | GPT-6.2-sol · `xhigh`，支持图片输入 | 只读证据 + 图像审阅 + 校验脚本 | `reviews/99-final-review.{json,md}` |

## 留存与人工复审

完成终审后运行：

```powershell
.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\review_archive.py summarize projects\<slug>\runs\<run-id>
.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\build_report.py projects\<slug>\runs\<run-id>
```

自动产出并校验：
- `projects/<slug>/runs/<run-id>/reviews/review_summary.json`（结构化索引与交接链 `sha256` 校验结果）
- `projects/<slug>/runs/<run-id>/reviews/decision_audit_trail.md`（中文决策留痕文档：汇总终审结论、模型分工矩阵、关键决策与分歧时间线、人工复审签核清单）

> 字段强校验与中文终审：`review_archive.py` 强制校验每条 `findings`（`id`/`severity`/`claim`/`evidence_path`/`action_required`）与 `decisions`（`id`/`topic`/`proposal`/`status`/`rationale`）非空字段，默认配合中文终审汇报 `99-final-review.md` 与中文 `decision_audit_trail.md`。

> 门禁约束：多模型终审最高给出 `recommend-evidence-complete`（对应机械天花板 `EVIDENCE-COMPLETE`），绝不越权替代具名人工 `PASS`。

# Multi-Model Alternating Simulation Review Agents (`.omp/agents/`)

本目录定义面向 Fluent 仿真的 5 个隔离上下文 OMP Subagent，实现 `pre-checker → generator → runner ↔ corrector → final-reviewer` 的多模型交替审查与留存闭环。

## 角色与模型绑定

- **完整 5 阶段隔离审查**（默认用于正式对外交付、高风险物理/网格变更或争议复盘）：`pre-checker → generator → runner ↔ corrector → final-reviewer`。
- **2 阶段快轨（Fast Track）**（适用于常规 `setup` / `resume` / 参数微调）：合并只读准备为 **Plan-Propose**（单次探针 + `validate_code`），再由 `cfd-runner` 走 `apply_cfd_transaction` 执行并由终审核验收据（**Execute-Audit**），仍强制保留 `cfd-runner` 唯一写权限与 `decision_audit_trail.md` 留痕。

各 agent 的 `model` 引用 [项目角色映射](../config.yml)，`thinking-level` 在各 agent 内设置。CFD 角色不依赖全局模型槽位，也不继承其默认回退链。修改后对新启动的子会话生效。交接中的 `actor.model_id` 记录实际运行模型；若无法确认实际模型或终审与生成／执行落到同一模型，不得称为跨模型独立终审。

| Agent | 模型与推理档位 | Fluent 会话权限 | 交接输出 |
| --- | --- | --- | --- |
| `cfd-pre-checker` | `@cfd_analysis` · `high` | 只读探针，禁 `run_code` | `reviews/01-precheck-handoff.{json,md}` |
| `cfd-generator` | `@cfd_execution` · `high` | 只读 API 发现 + `validate_code` | `reviews/02-proposal-handoff.{json,md}` |
| `cfd-runner` | `@cfd_execution` · `medium` | **唯一独占** `connect`/`run_code`/`disconnect` | `reviews/03-execution-r{k}-handoff.{json,md}` |
| `cfd-corrector` | `@cfd_analysis` · `xhigh` | 只读证据 + `validate_code` | `reviews/04-correction-r{k}-handoff.{json,md}` |
| `cfd-final-reviewer` | `@cfd_final_review` · `xhigh` | 只读证据 + 图像审阅 + 校验脚本 | `reviews/99-final-review.{json,md}` |

## Handoff Schema

`review_archive.py` 是机器校验者；所有角色共用以下接口，不再各自复制字段表。

- 每条 `findings[]`：`id`、`severity`（`blocker|major|minor|info`）、`claim`、`evidence_path`、`action_required`，全部为非空字符串。
- 每条 `decisions[]`：`id`、`topic`、`proposal`、`status`（`proposed|approved|rejected|revised|escalated-to-human`）、`rationale`，全部为非空字符串。
- `actor.fresh_context` 必须为 `true`；`upstream_handoff.sha256` 必须与上游文件匹配。
- Markdown 与 JSON 叙述字段默认中文；代码、路径、字段名、命令与枚举保留原文。
- 多模型终审最高给出 `recommend-evidence-complete`（对应机械天花板 `EVIDENCE-COMPLETE`），绝不越权替代具名人工 `PASS`。

## 留存与人工复审

完成终审后运行：

```powershell
.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\review_archive.py summarize projects\<slug>\runs\<run-id>
.venv\Scripts\python.exe .omp\skills\fluent-sim-flow\scripts\build_report.py projects\<slug>\runs\<run-id>
```

自动产出并校验：

- `projects/<slug>/runs/<run-id>/.evidence/reviews/review_summary.json`（结构化索引与交接链 `sha256` 校验结果）
- `projects/<slug>/runs/<run-id>/.evidence/reviews/decision_audit_trail.md`（中文决策留痕文档：汇总终审结论、模型分工矩阵、关键决策与分歧时间线、人工复审签核清单）

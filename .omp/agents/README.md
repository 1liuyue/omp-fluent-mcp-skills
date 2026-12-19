# Fluent 三角色审查

主会话持有冻结的运行契约并按根目录 `AGENTS.md` 选路。角色绑定见 [项目配置](../config.yml)，改动对新子会话生效。每次派发使用全新上下文，仿真生命周期仍按 `.omp/skills/fluent-sim-flow/references/steps.md`。

| Agent | 模型与推理档位 | 权限 | 交接文件名（不含扩展名） |
| --- | --- | --- | --- |
| `cfd-planner` | `@cfd_execution` · high | 只读探针、静态校验、编写提案 | `02-proposal-r{k}-handoff` |
| `cfd-runner` | `@cfd_execution` · medium | 唯一获准操作实时会话和提交 Fluent 事务的角色 | `03-execution-r{k}-handoff` |
| `cfd-reviewer` | `@cfd_review` · xhigh | 只读检查原始证据、打开图件、生成审查文档 | 预审 `01-plan-review-r{k}`、诊断 `04-correction-r{k}-handoff`、终审 `99-final-review-r{k}` |

## 派发与退回

- 规划通过后交执行，高风险先交预审。预审 `proceed` 后执行者同时核对原提案和预审意见。修改提案后旧预审失效。
- 执行成功交终审，异常交诊断。审查员只给诊断、证据与复验条件。改变数值策略必须由规划者修订。仅需重绘或按原方案补证时直接退执行。复验必须打开新上下文。
- `revise` 写明目标角色、需要补齐的证据和复验条件。只重做受影响步骤，保留既有轮次。重试扣减已冻结的恢复预算。无授权、预算耗尽、`block`、`reject` 或 `escalate` 时停止自动推进。
- 单独复核旧成果时仅在当前交接目录或回复中记录结论。缺少原生产模型信息时标注独立性未核实，不向历史运行追加文件。

## Handoff Schema

当前运行的 `.evidence/reviews/` 下成对写 JSON 和中文 Markdown。每种文件按轮次追加，禁止覆盖。以 `upstream_handoff` 串联实际顺序，文件名前缀只区分用途。

- `schema_version=1`，`handoff_id` 在本次运行内唯一，另填 `run_id`、`round`、带时区的 `created_utc`、`stage`（`planner`、`runner`、`reviewer`）、`verdict`、`evidence_refs[]`、`findings[]`、`decisions[]` 和 `next_stage_contract`（`target_agent`、`allowed_actions`、`must_verify`）。审查员另填 `review_kind`（`plan`、`diagnosis`、`final`）。
- `actor` 记录 `agent`、实际 `model_id` 和 `fresh_context=true`。使用模型本身的标识，不用角色别名、推理档位或上下文长度区分模型。实际身份不可核实时记录 `unknown`。审查模型与规划和执行分组隔离，回退不能跨组。
- 首份 `upstream_handoff=null`。后续提供上份 JSON 的逻辑路径 `path`（如 `reviews/02-proposal-r1-handoff.json`）与 `sha256`，可用 `python -m omp_platform.checks.review_archive hash <file>` 计算。交接前核对原始证据与范围。
- `findings[]` 每项含非空字符串 `id`、`severity`（`blocker|major|minor|info`）、`claim`、`evidence_path`、`action_required`。
- `decisions[]` 每项含非空字符串 `id`、`topic`、`proposal`、`status`（`proposed|approved|rejected|revised|escalated-to-human`）、`rationale`。逐项记录分歧和处置。

## 归档与验收

```powershell
.venv\Scripts\python.exe -m omp_platform.checks.review_archive summarize projects\<slug>\runs\<run-id>
.venv\Scripts\python.exe -m omp_platform.checks.build_report projects\<slug>\runs\<run-id>
```

在 `.evidence/reviews/` 核对 `review_summary.json` 和 `decision_audit_trail.md`。归档 `status=PASS` 仅代表交接链校验通过。跨模型终审须同时满足 `chain_intact`、`has_final_review`、`heterogeneous_final_review` 为真，且末次 `final_ai_verdict=recommend-evidence-complete`。任何新提案、执行或诊断都会使上次终审过期。AI 终审最高建议 `EVIDENCE-COMPLETE`，签核另按契约执行。

旧五角色交接由归档器兼容读取，禁止改名或回写历史记录。

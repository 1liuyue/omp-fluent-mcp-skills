# AI Fluent 全流程升级实施计划

> 目标：把 AI Fluent 仿真从“工具集合 + 文档约定”升级为“版本化流程契约 + 硬阻断 + 可审计授权 + 简洁人工视图”。
>
> 关联基线：`docs/current-flow-sop.md`、`.omp/skills/fluent-sim-flow/SKILL.md`、`GLOSSARY.md`、`docs/adr/0001-version-bound-workflow-contract-and-delegated-authority.md`。

## 1. 硬约束

1. `.omp/skills/fluent-sim-flow/scripts/` 保持纯 stdlib，禁止导入 `omp_platform` 或第三方库。
2. 脚本行数预算不得上调：`script_lines <= 7800`、`core_script_lines <= 5580`、`tool_script_lines <= 2226`。
3. 源几何、网格、case/data 只读；新产物写入唯一 run 目录。
4. 机械校验最高 `EVIDENCE-COMPLETE`；`Physical PASS` 必须具名人类，`Delegated PASS` 必须绑定 Permission Grant。
5. 所有 JSON 落盘 `allow_nan=False`。
6. 新 writer 只写新布局；validator 双读新旧布局；历史 run 不原地迁移。
7. 任何 step、gate、premise 或审批语义变更提升 `contract_revision`，旧签认失效。

## 2. Canonical 流程模型

### 2.1 三个正交维度

- `workflow_phase`：唯一生命周期轴，`frame → baseline → execute → verify → decide`；`recovery` / `cleanup` 为横切子阶段。
- `tool_phase`：MCP 工具可见性投影，`frame / mesh / solve / post / audit`。
- `evidence_level`：证据成熟度标签，`L0–L4b`。

禁止把 MCP `audit` phase、run mode `audit` 与生命周期 `verify/decide` 混为同一概念。

### 2.2 Workflow Steps

| Step | Lifecycle | Tool Phase | Evidence Level | 必需 Gate | Owner | Recovery |
|---|---|---|---|---|---|---|
| `frame_run` | frame | frame | L0 | environment, inputs, resource_capacity | ai-orchestrator + human-operator | request-human / stop |
| `audit_inputs` | frame / baseline | frame, mesh | L1 | inputs, mesh | ai-orchestrator | retry-readonly / return-L0 |
| `preflight_physics_resources` | frame / baseline | frame | L2 | baseline_audit, resource_capacity | ai-orchestrator | retry-readonly / return-L0 |
| `baseline_session` | baseline | frame, mesh | L1/L2 | environment, compatibility_closure, baseline_audit, mesh | ai-orchestrator | retry-readonly / request-human |
| `validate_setup` | baseline | mesh | L2 | mesh, initialization, wall_resolution | ai-orchestrator | rollback-checkpoint / request-human |
| `execute_solve` | execute | solve | L3 | initialization, resource_capacity, mesh | cfd-runner | rollback-checkpoint / request-human / stop |
| `audit_convergence_conservation` | verify | solve, post, audit | L3 | convergence, conservation | ai-orchestrator | retry-readonly / rollback-checkpoint |
| `validate_results` | verify | post, audit | L4a | wall_resolution, reference_consistency, grid_independence, time_step_independence, statistical_stationarity, cross_run_comparability | ai-orchestrator | retry-readonly / return-L0 |
| `render_and_audit_figures` | verify | post, audit | L4b | figure_table_integrity | ai-orchestrator | retry-readonly / request-human |
| `decide_delivery` | decide | audit | Delivery | delivery + all applicable gates | human-operator 或 full-delegation AI | request-human / stop |

条件 Gate 由 `premise` 决定；`premise=false` 产生 `N/A`，不得写死为每 run 必过。

### 2.3 Step 契约字段

`id`、`lifecycle_phase`、`tool_phase[]`、`evidence_level[]`、`requires.input_roles[]`、`requires.evidence[]`、`requires.gates[]`、`requires.approval`、`allowed_mutating_tools[]`、`recovery_route`、`completion_predicate`、`owner_role`。

人类源为 `references/steps.md`，由 `gate_table.Contract` 解析；`run.json.steps` 在未来 WP 中冻结实例并记录 `steps_sha256`。

## 3. 授权与签核

### 3.1 Permission Grant

任务开始时询问：

> 请选择本次仿真任务的 AI 权限：  
> **1. 只读检查（read-only）**：AI 可读取文件、运行离线检查与后处理；不修改 Fluent、网格或 case/data，不迭代。  
> **2. 批准写操作（write-approved）**：AI 可执行授权范围内的 Fluent 写操作与有界迭代；物理结论、`FAIL-ACCEPTED` 和最终 `PASS` 仍需人工签核。  
> **3. 全权委托（full-delegation）**：AI 可连续执行写操作、验证、出图与交付，并可出具 `Delegated PASS`；授权仅对当前 run 有效，输入/契约变化或撤销后失效。

- 未回答默认 `read-only`。
- Grant 记录：`grantor`、`scope`、任务文本哈希、`contract_revision`、时间、撤销状态。
- 每个受权动作记录 `grant_id`。
- 撤销工具：`revoke_grant`。
- Full-delegation 不得覆盖源文件、绕过许可/资源红线或对外发布。

### 3.2 Version-Bound Signoff

每条 `PASS` / `FAIL-ACCEPTED` 增加 `signoff`：

- `subject`
- `contract_revision`
- `steps_sha256`
- `input_digests[]`
- `evidence_digests[]`
- `criterion_ids[]`
- `observed`
- `signed_utc`
- `approver` / `approval_method` 或 `accepted_by` / `consequence`

`Delegated PASS` 使用 `verdict="PASS"`、`approval_method="delegated"`、`signoff.grant_id`、`signoff.delegated_by`。evaluator 与 validator 双向重算 `subject`，不匹配即失效。

## 4. 人工视图与产物布局

### 4.1 目标布局

```text
run/
├── README.md
├── inputs/
├── case/
│   ├── <name>.cas.h5
│   └── <name>.dat.h5
├── results/
│   ├── v1/
│   │   ├── figures/
│   │   ├── tables/
│   │   └── report.md
│   └── v2/
└── .evidence/
    ├── run.json
    ├── manifest.json
    ├── current.json
    ├── gates.json
    ├── events.jsonl
    ├── v1/
    │   ├── evidence/
    │   ├── figures/
    │   ├── qa/
    │   └── receipts/
    ├── v2/
    ├── checkpoints/
    └── logs/
```

- 重新求解：创建新 run 目录。
- 继续迭代：留在原 run。
- 重新审计/出图：创建 `results/vN/` 与 `.evidence/vN/`。
- `case/` 只随新求解状态变化。
- `current.json` 指向当前 `Result Version`；机械门禁通过后提升，但签核前标记 `pending-signoff`。
- 不自动删除历史版本；只提供 `list` / `show` / `export`。

### 4.2 Run 命名

开始时询问人工输入 `<case>-<task>`：

```text
<case>-<task>-<MMDD-HHmm>
```

示例：

```text
case80-solve-1213-0520
case80-check-1213-0610
case100-plot-1213-0700
```

- `case` / `task`：小写字母、数字、连字符，长度 2–20。
- 时间：创建时本地时间；完整 UTC 写入 `README.md`。
- 同分钟重名：改用 `MMDD-HHmmss`。
- 名称冻结写入 `run.json` 与 `README.md`。
- 状态不进入目录名。
- 历史 run 不改名，补录到 `projects/<slug>/runs/INDEX.md`。

### 4.3 README.md 固定八节

1. 本轮任务与授权
2. 输入文件与 SHA-256
3. 完整仿真设置
4. 执行记录
5. 结果摘要
6. 证据索引
7. 偏差与未验证项
8. 签核

### 4.4 Manifest

`manifest.json` 是唯一产物索引；`outputs.json` 仅作为兼容投影。

字段：`schema`、`run_name`、`contract_revision`、`current`、`artifacts{canonical-id:{kind,step,result_version,path,sha256,producer,sources[],inspected,supersedes}}`。

## 5. MCP 控制工具

新增：

- `create_run`
- `request_permission_grant`
- `approve_gate`
- `revoke_grant`
- `promote_round`

所有工具必须进入 `_tool_catalog.py`，注解、phase、依赖图与 `expected-tools.json` 机械同步。

## 6. 实施工作包

### WP1：流程契约与领域文档

- 新增 `references/steps.md`；为保持 16 个 reference 文件上限，将 `references/questions.md` 合并进 `references/modes.md#decision-policy` 并更新所有链接。
- 扩展 `gate_table.Contract` 解析、校验 Step。
- `contract_revision` 3→4。
- 更新 `gate_schema` 输出，包含完整 Step 投影。
- 完善 `GLOSSARY.md` 与 ADR-0001。
- 验收：Step 解析、交叉引用、schema 同步、lint 预算全部通过。

### WP2：Human View 与 Evidence Store

- 实现 `inputs/`、`case/`、`results/vN/`、`.evidence/vN/`。
- 实现 `manifest.json`、`current.json`、Result Version 提升。
- `RunArtifactStore` 支持新布局与路径约束。
- 验收：新 run 无根级 `derived/raw/qa`；重复出图生成 v2；旧 hash 不变。

### WP3：Permission Grant 与 Version-Bound Signoff

- 实现 Grant 记录、校验、撤销。
- 实现 `signoff.subject` 与 evaluator/validator 双向校验。
- 实现 `Delegated PASS`。
- 验收：输入/证据/revision 变化使旧签认失效；未授权写入被阻断。

### WP4：Step 前置阻断与 MCP 控制工具

- 实现 `_require_step`。
- 实现五个 MCP 控制工具。
- `run.json.steps` 冻结契约实例。
- 工具 phase 从契约投影。
- 验收：缺证据 step 在 Fluent 写前被阻断；只读 phase 物理隐藏写工具。

### WP5：L3/L4 证据闭环

- `iterate()` 前强制 setup plausibility、license、preflight。
- L4a 产物自动进入 gate plan。
- L4b compose 自动执行 `figure_qc` / `figure_acceptance`。
- 恢复状态机接入 MCP。
- 验收：真实或 mock E2E 中，L3/L4a/L4b 无手工改 `gates.json`。

### WP6：迁移、文档与验收

- 实现 `scripts/migrate_run.py`。
- 更新 SOP、Skill、templates、validator-map、agents。
- 正负向 drill 与历史 run 回归。
- 验收：历史 run 退出码不变；新 run 全流程闭合。

## 7. 验收记分卡

- Step 契约覆盖率：100%
- 负向 drill 通过率：100%
- 缺证据阻断率：100%
- 过期签认数：0
- 未授权绕过次数：0
- 授权记录覆盖率：100%
- 失败定位完整率：100%（必须给出 step、缺失证据、recovery route）

## 8. 闭环补齐记录

- 工具 phase 由 `tool_registry.projected_phases` 从 Workflow Step 契约投影，catalog 只保存 tool→step 映射。
- GuardedFluentRun 的受权事件记录 `grant_id`；失败异常携带 `step_id`、`missing_evidence` 与 `recovery_route`。
- `current.json` 与 `manifest.current` 记录 `pending-signoff` / `signed`；L4a 重写与 run 内重绘自动分配下一 Result Version。
- Human Summary 在 create、finalize、签核、提升与迁移时自动更新；`INDEX.md` 自动维护并提供全量补录脚本。
- `list_artifacts` / `show_artifact` / `export_artifact` 提供 manifest 优先、有界且防路径逃逸的产物视图。
- Delivery 签认引用 `gates.json` 时使用稳定投影哈希，避免自引用失效。
- `tests/test_workflow_full_closure.py` 以具名 Physical PASS 完成 revision 4 新 run 的 `validate_run --check-inputs` exit 0 闭环。

## 9. 兼容策略

- `contract_revision` 3→4。
- 新字段存在才严格校验；rev≤3 只读兼容。
- 历史 run 不移动、不改名、不改写。
- 迁移创建新 run 目录，复制输入、重算哈希、重验、重新签核。
- `validate_run.py --report` 仍禁止写入 run 目录。

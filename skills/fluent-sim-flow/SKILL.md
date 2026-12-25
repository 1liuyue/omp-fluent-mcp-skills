---
name: fluent-sim-flow
description: 通用 Ansys Fluent 24.2 SP0 仿真全流程编排：按 L0-L5 分层 MCP、按需记忆召回、3 种正交网格、冻结物理规格、Saga 事务与多证据收敛完成可复现 CFD 仿真。
---

# fluent-sim-flow

## When to use

- 从自然语言、STEP 或已有 Case/Data 规划仿真、续算、网格敏感性与参数研究。自动实算覆盖稳态压力基单流体工况（`CaseSpecIR v2`），以及带 `qualify` 与 `udf` 带外授权（`oob-tty`/`oob-hmac-token`）的多区域共轭传热/导热与确定性编译 UDF 工况（`schema_version == 3`）。
- 需要严格执行 `inputs/` 不可变、冻结 `project.json`、带外 `Permission Grant` 与证据留痕的正式仿真任务。
- **跨项目隔离与通用底座复用**：新建仿真任务除非用户显式指明参考历史项目路径，严禁扫描或读取 `projects/` 下其他已有算例；即便物理模型超出 `CaseSpecIR` 暂需自定义脚本，也必须优先复用零授权只读工具（`env_probe`、`memory_query`、`api_discover`、`mesh_audit`、`omp-fluent mesh-check`、`omp-fluent reopen-check`）并经 `omp-fluent ingest-run` 纳入 `RunStore` 取证链。
- **跨项目隔离与通用底座复用**：新建仿真任务除非用户显式指明参考历史项目路径，严禁扫描或读取 `projects/` 下其他已有算例；即便物理模型超出 `CaseSpecIR` 暂需自定义脚本，也必须优先复用零授权只读工具（`env_probe`、`memory_query`、`api_discover`、`mesh_audit`、`omp-fluent mesh-check`、`omp-fluent reopen-check`）并经 `omp-fluent ingest-run` 纳入 `RunStore` 取证链。

## When not to use

- 仅对已有 `.cas.h5`/`.dat.h5` 做零许可离线读取与统计（请改用 `fluent-data-offline`）。
- 仅制作或审计科研单图/组图（请改用 `journal-figure`）。
- 本机 ANSYS/FlexNet 许可证服务离线或签出失败（请先用 `ansys-license-recovery`）。

## Available MCP capabilities

- **L0 (`env`)**：`env_probe`、`memory_query`
- **L1 (`frame`)**：`run_status`、`case_inspect`、`api_discover`、`physics_check`、`create_run`、`set_workflow_phase`、`grant_manage`、`connect`、`disconnect`
- **L2 (`mesh`)**：`geometry_audit`、`geometry_prepare`、`mesh_audit`、`switch_to_solver`
- **L3 (`solve`)**：`cfd_transaction`、`solve_monitor`、`solve_control`、`recovery_diagnose`、`recover_tx`
- **L4 (`post`)**：`field_extract`、`flux_audit`、`validation_audit`
- **L5 (`deliver`)**：`figure_render`、`figure_audit`、`report_build`、`approve_gate`、`cleanup_run`、`distill_pitfall`

## Execution workflow

稳态任务在冻结前、提交前和判断停止原因时读取[收敛规则](references/convergence.md)。按缩放方式和方程生成阈值，保留确认过的精度要求。向用户列出目标量、加权方式、单位、守恒基准、实际观察跨度及连续达标批次。求解时核对 `solve_monitor.diagnosis` 与最新批次的 `reasons`。出现停滞、振荡或假收敛风险时，核验自动召回卡、触发步号与同窗证据，按[恢复规则](references/recovery.md)区分只读建议和已授权计划。满足联合判据后及时停止。

先用用户的话复述要做的决定。由助手读文件、核对单位、拟方案、准备命令、执行获准任务并交回文件链接。区分有据可查的输入、建议假设和真正需要补充的资料，只合并询问影响结论的问题。每次提案交代 Run、动作、预算、停止条件和独立批准步骤。人工批准后核实权限再接着做。不得代批、代签或索取密钥。

**每次进入阶段都核对返回的 `memory`。** 环境体检、创建 Run 和正常切换阶段时先看摘要、来源与命中原因，按[记忆使用规则](references/memory-flywheel.md)选读最相关的 1–2 张。冻结后统一用本次 `run_dir`，禁止沿用上一工况的建议。只读工作按阶段查询，不为获取记忆而切层。默认用本机混合检索，正文的 `revision` 与取舍理由一并保留。建议不能代替证据、授权或改变冻结规格。

1. **L0 环境与记忆预检**。调用 `env_probe()` 确认能力并核对 L0 建议。用 `api_discover(capabilities=true)` 区分声明与实测，只认 `verified_live` 并核对证据 Run ID。冻结前用任务原话和介质、内外流条件调用 `memory_query(mode="l1", stage="L1", query=...)`。已有项目时传 `project_dir`。立项标题和决策应写明当前工况及要回答的问题。
2. **L1 立项与量级核算**：调用 `physics_check(...)` 计算 $Re$、$Ma$、首层高度 $h_0$；立项时必须将用户原始任务 Prompt 与澄清结论经 `omp-fluent register-input <project_dir> --category prompts --file ...`（或 `init-project --prompt-file`）归档至 `inputs/prompts/<YYYYMMDD-HHmm>-prompt.md` 并写入 `inputs/input_manifest.json`（源几何同理经 `register-input` 登记）；冻结前先按 `journal-figure` 核实报告所需的物理量、测面、保存窗口和可用模板，写入支持的 `figures`。对需要的原始数据与额外后处理单独列计划。调用 `create_run(...)` 初始化 `runs/<run_id>` 并冻结 `spec-snapshot.json`（哈希同步锚定至 `state.db`）；需要写操作时先 `grant_manage(action="propose", scope="write-approved", allow_actions=[...])` 生成 3600s 有效期的 `challenge_nonce`，请人工在带外 CLI 执行 `omp-fluent grant approve`（高安全环境可启用 `--approval-token` 或 `--require-tty`）。
3. **L2 几何与网格**。用 `geometry_audit` 核查 STEP，按 [网格指南](references/meshing.md) 选型和校验尺度，用 `mesh_audit` 只读检查质量。要登记面积，切换到 `mesh` 层，使用 `cfd_transaction(patch={"register_boundary_areas": True}, boundary_areas=areas_m2, ...)` 预览，取得 `mesh` 授权后提交。求解端不得覆盖已登记面积。新网格转入求解前读取 `omp-public/contracts/mesh-to-solve` 正文，逐项比对实测值与工况限值，缺证或未达标就暂缓求解。
4. **L3 设置与求解**：在 `solve` 层先预览。受控 v2 后台求解用 `cfd_transaction(dry_run=True, patch={"solve_spec": True}, ...)`，核对 `compiled_ops` 和授权后只提交一次 `solve_control(action="submit", run_dir=...)`。确认已排队，由助手启动同环境的 Worker。不要再手动连接或提交求解事务。直接事务路径只在明确使用该路径时按相同参数、预览摘要和幂等键提交。用 `solve_monitor()` 监控，离线用 `parse_fluent_trn(...)` 复核；异常时检查 `memory.next_step` 并用 `recovery_diagnose` 只读推演。自动调参只由 Worker 按冻结的单变量计划和 `solve`、`recover` 权限执行，按 [恢复规则](references/recovery.md) 处理。
5. **L4 守恒与验证**：调用 `flux_audit(...)`（同样执行 `spec-snapshot.json` fail-closed 完整性校验）与 `validation_audit(...)` 核验质量/能量守恒、$y^+$ 分布与 GCI（$1 \le p \le 2$）；离线读取 CFF 多片面场与壁面 `y+` 必须使用 `read_cff_face_field_merged(...)` 与 `extract_wall_yplus_stats(...)`，严禁仅读单片或把缺失/`NaN` 记为 `0`。
6. **L5 图件与交付**：核对 `deliver` 授权并切到交付层，先看 Worker 已生成的文件。按 `journal-figure` 核对实际图片、稿件尺寸、嵌入字体、色标、图注和清单。仅有配方时不得报告成图。有实际取舍时在 `report_build` 中传入 `memory_decisions`，核验 `memory_learning` 候选状态。生成报告后运行 `omp-fluent build-report <run_dir> --check` 校验自动同步标记（含 Recovery State 与图件 SHA-256 前缀），按证据机械推进 `approve_gate(..., verdict="EVIDENCE-COMPLETE")`，按需 `cleanup_run(dry_run=True)` 预览清理中间检查点（真实清理需 Grant 包含 `"deliver"`），最后交人工带外签发 `Physical PASS`。

## Specialist references (on-demand)

- [geometry.md](references/geometry.md) · [meshing.md](references/meshing.md) · [physics.md](references/physics.md) · [convergence.md](references/convergence.md) · [recovery.md](references/recovery.md)
- [validation.md](references/validation.md) · [parametric.md](references/parametric.md) · [report.md](references/report.md) · [optimization.md](references/optimization.md)
- [multi-model-review.md](references/multi-model-review.md) · [freecad-modeling.md](references/freecad-modeling.md) · [memory-flywheel.md](references/memory-flywheel.md) · [v242-sp0-compat.md](references/v242-sp0-compat.md) · [layered-mcp.md](references/layered-mcp.md)

## Failure handling

- 越层写入返回 `layer_blocked` 时，先检查当前阶段是否满足前置门禁，再显式 `set_workflow_phase`；越权返回 `permission_denied` 时，检查当前 Grant 的 `allow_actions` 是否涵盖目标操作（`mesh`/`solve`/`deliver`）。
- 遇 `spec_precheck_blocked` 时，按返回 `repairs` 修正物理参数、补传 `boundary_areas` 或核实边界单位，绝不绕过冻结规格；遇 `spec_snapshot_tampered` 或 `spec_snapshot_missing` 时，立即中止并人工核查 `input/spec-snapshot.json` 是否被意外改动或删除。
- 事务落入 `unknown-interrupted` 时，系统自动冻结所有写工具（`cfd_transaction`、`switch_to_solver`、`cleanup_run(dry_run=False)` 与除 `interrupt` 外的 `solve_control`），此时仅允许必要时执行 `solve_control(action="interrupt")` 紧急停算，并提示人工核查后在带外 CLI 执行 `omp-fluent recover-tx`。

## Completion criteria

- `inputs/` 哈希未改动（含 `inputs/prompts/` 原始任务 Prompt 与源几何均已登记于 `inputs/input_manifest.json`），`solve/final/` 产物已在 `state.db` 登记且通过实时校验。
- 仅在全部适用证据齐全时将门禁推进至 `EVIDENCE-COMPLETE`；任何缺失证据诚实记为 `UNKNOWN`，不适用项记为 `N/A`。

## Example tool calls

```mcp-tool-example
env_probe()
memory_query(mode="l1", stage="L2", query="近壁网格的第一层高度怎么确定")
physics_check(velocity_m_s=5.0, length_m=0.2, density_kg_m3=1.2, viscosity_pa_s=1.8e-5)
```

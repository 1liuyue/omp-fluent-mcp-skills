---
name: fluent-sim-flow
description: 通用 Ansys Fluent 24.2 SP0 仿真全流程编排：按 L0-L5 分层 MCP、按需记忆召回、3 种正交网格、冻结物理规格、Saga 事务与多证据收敛完成可复现 CFD 仿真。
---

# fluent-sim-flow

## When to use

- 从自然语言需求、STEP 几何或已有 case/data 发起新的稳态/瞬态 CFD 仿真、续算、网格无关性（GCI）或参数化研究。
- 需要严格执行 `inputs/` 不可变、冻结 `project.json`、带外 `Permission Grant` 与证据留痕的正式仿真任务。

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

1. **L0 环境与记忆预检**：调用 `env_probe()` 确认能力，调用 `memory_query(mode="l1", stage="L1")` 按需查阅本阶段工程记忆。
2. **L1 立项与量级核算**：调用 `physics_check(...)` 计算 $Re$、$Ma$、首层高度 $h_0$；立项时必须将用户原始任务 Prompt 与澄清结论经 `omp-fluent register-input <project_dir> --category prompts --file ...`（或 `init-project --prompt-file`）归档至 `inputs/prompts/<YYYYMMDD-HHmm>-prompt.md` 并写入 `inputs/input_manifest.json`（源几何同理经 `register-input` 登记）；调用 `create_run(...)` 初始化 `runs/<run_id>` 并冻结 `spec-snapshot.json`（哈希同步锚定至 `state.db`）；需要写操作时先 `grant_manage(action="propose", scope="write-approved", allow_actions=[...])` 生成 3600s 有效期的 `challenge_nonce`，请人工在带外 CLI 执行 `omp-fluent grant approve`（高安全环境可启用 `--approval-token` 或 `--require-tty`）。
3. **L2 几何与三选一网格**：调用 `geometry_audit(step_path=...)` 核查非 ASCII、单位与 `BREP_WITH_VOIDS`，必要时 `set_workflow_phase(layer="mesh")` 后 `geometry_prepare(...)`；生成网格前先调用 `validate_mesh_unit_config(...)` 防止 `mm`/`m` 混用与双倍缩放，按 [references/meshing.md](references/meshing.md) 在 3 种正交方法间选型并通过 `mesh_audit(run_dir=..., boundary_areas={...})` 质量门禁（传入 `boundary_areas` 会自动持久化至 `state.db`，供后续 `cfd_transaction` 跨会话物理预检复用）。
4. **L3 受控设置与求解**：切换 `set_workflow_phase(layer="solve")`；所有 Fluent 状态修改必须走 `cfd_transaction(dry_run=True)` 经 `CaseSpecIR` 预检并输出 `compiled_ops` 预览后再提交；定期调用 `solve_monitor()`，离线复核 `.trn` 时使用 `parse_fluent_trn(...)` 区分耦合多列残差与冻结流场组分残差，异常时走 `recovery_diagnose(run_dir=...)` 执行持久化有界单变量恢复（若触发 `halted`，离线报告将自动降级为 `BLOCKED` 直至人工 `reset_recovery_state`）。
5. **L4 守恒与验证**：调用 `flux_audit(...)`（同样执行 `spec-snapshot.json` fail-closed 完整性校验）与 `validation_audit(...)` 核验质量/能量守恒、$y^+$ 分布与 GCI（$1 \le p \le 2$）；离线读取 CFF 多片面场与壁面 `y+` 必须使用 `read_cff_face_field_merged(...)` 与 `extract_wall_yplus_stats(...)`，严禁仅读单片或把缺失/`NaN` 记为 `0`。
6. **L5 图件与交付**：切换 `set_workflow_phase(layer="deliver")`；出图遵守 `colorbar_policy`（线性等距、统一小数位、零截断、诚实对数标签）并运行 `check_colorbar_ticks(...)`；生成报告 `report_build(...)` 后运行 `omp-fluent build-report <run_dir> --check` 校验自动同步标记（含 Recovery State 与图件 SHA-256 前缀），再机械推进 `approve_gate(..., verdict="EVIDENCE-COMPLETE")`，按需 `cleanup_run(dry_run=True)` 预览清理中间检查点（真实清理需 Grant 包含 `"deliver"`），最后交人工带外签发 `Physical PASS`。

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
memory_query(mode="l1", stage="L2", query="y+")
physics_check(velocity_m_s=5.0, length_m=0.2, density_kg_m3=1.2, viscosity_pa_s=1.8e-5)
```

# 发散诊断与有界单变量恢复（`references/recovery.md`）

1. **先读证据再决策**：调用 `solve_monitor()`、`memory_query(mode="pitfalls", error_text=...)` 与只读的 `recovery_diagnose(...)`。只有确定调整时，才把 `symptom`、`current_residual` 和 `proposed_changes` 放入 `cfd_transaction` 的 `patch.recovery`，按求解事务预览、授权并提交。仅支持 `urf_pressure` 或 `urf_momentum`。检查点由执行器建立，扣减预算后即使回滚也计一次尝试。
2. **硬边界立即停机**：遇 `negative_cell_volume`、`nan_or_inf`、负残差、`license_lost`、`mesh_topology_corrupt` 或 `physics_assumption_change`，禁止自动试错。
3. **单变量与预算约束**：每次恢复仅允许调整 **1 个** 数值参数，且必须存在有效检查点；若残差恶化或预算耗尽立即停机。
4. **严禁作弊恢复**：禁止通过放宽残差或守恒容差换取“通过”。

## 先分辨信号

新冻结的监控策略 v3 仅在主导方程也停滞、无其他信号、原最大残差比条件满足时才考虑冻结计划。诊断可在无恢复权限时运行。`oscillation`、`false_convergence` 或 `divergence` 先只读复核，检查采样、缩放、边界、守恒和监控量。禁止改称停滞来触发调参。趋势提示不能覆盖硬停机原因。旧快照按其版本复核。

## 停滞时的自动恢复

1. 收到异常后结合阶段摘要和原始监测记录定位问题。检查冻结的求解阶段序号 `stage_index`，从 0 开始计数，与 L0–L5 工作流分开。只有确认有效检查点时才传 `has_valid_checkpoint=true`。用 `symptom="stagnation"`、当前实测残差比和该序号只读检查下一项 `memory.frozen_worker_step`。
2. 确认该阶段的 `monitor.recovery`、步数预算、实机已验证的松弛参数、授权范围和会话归属。诊断返回的计划仅供核对。已由 Worker 执行的任务禁止重复提交调整。缺数据或无计划时先汇报，不能从相似案例推断控制值。
3. Worker 按冻结策略判定停滞，在检查点后执行单项调整并回读。试验窗口不足、残差比未改善或权限失效时停止。回滚未核实按中断处理。禁止改变物理模型、边界或放宽验收要求。

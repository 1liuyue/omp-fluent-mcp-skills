# 发散诊断与有界单变量恢复（`references/recovery.md`）

1. **先读证据再决策**：调用 `solve_monitor()`、`memory_query(mode="pitfalls", error_text=...)` 与只读的 `recovery_diagnose(...)`。只有确定调整时，才把 `symptom`、`current_residual` 和 `proposed_changes` 放入 `cfd_transaction` 的 `patch.recovery`，按求解事务预览、授权并提交。仅支持 `urf_pressure` 或 `urf_momentum`。检查点由执行器建立，扣减预算后即使回滚也计一次尝试。
2. **硬边界立即停机**：遇 `negative_cell_volume`、`nan_or_inf`、负残差、`license_lost`、`mesh_topology_corrupt` 或 `physics_assumption_change`，禁止自动试错。
3. **单变量与预算约束**：每次恢复仅允许调整 **1 个** 数值参数，且必须存在有效检查点；若残差恶化或预算耗尽立即停机。
4. **严禁作弊恢复**：禁止通过放宽残差或守恒容差换取“通过”。

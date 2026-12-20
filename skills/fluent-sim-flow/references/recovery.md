# 发散诊断与有界单变量恢复（`references/recovery.md`）

1. **先读证据再决策**：调用 `solve_monitor()`、`memory_query(mode="pitfalls", error_text=...)` 与 `recovery_diagnose(symptom=..., current_residual=..., proposed_changes=...)`。
2. **硬边界立即停机**：遇 `negative_cell_volume`、`nan_or_inf`、负残差、`license_lost`、`mesh_topology_corrupt` 或 `physics_assumption_change`，禁止自动试错。
3. **单变量与预算约束**：每次恢复仅允许调整 **1 个** 数值参数，且必须存在有效检查点；若残差恶化或预算耗尽立即停机。
4. **严禁作弊恢复**：禁止通过放宽残差或守恒容差换取“通过”。

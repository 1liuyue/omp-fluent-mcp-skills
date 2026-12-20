# 验证、壁面 y+、GCI 与实验对账（`references/validation.md`）

1. **壁面 $y^+$ 核验**：调用 `validation_audit(mode="yplus", yplus_values=..., wall_treatment=...)`，按互斥 5 区间统计。
2. **严格网格收敛指数（GCI）**：调用 `validation_audit(mode="gci", phi_coarse=..., phi_medium=..., phi_fine=..., r21=..., r32=...)`；仅当单调收敛且表观阶 $1 \le p \le 2$ 时输出 `gci_valid`，否则诚实降级为 `sensitivity_only + UNKNOWN`。
3. **现场/实验测点覆盖率（F1a–F1d）**：调用 `validation_audit(mode="field_coverage", planned_ids=..., observed_records=...)`，自动拦截缺漏测点、重复 ID、非有限值与近零分母失真。

# 多证据收敛与守恒判断（`references/convergence.md`）

1. **禁止单残差判定**：必须联合检查全启用方程残差、质量守恒、能量守恒（开启能量时）、关键工程监控量平稳性与非有限数检测。
2. **诚实缺省语义**：任意必需方程残差缺失或含 `NaN`/`Inf` 绝不判收敛，分别返回 `UNKNOWN` 或 `FAIL`。
3. **规格对账**：调用 `flux_audit(run_dir=..., observed_metrics=...)` 对照 `spec-snapshot.json` 输出机器可审计的达标矩阵（机械上限 `EVIDENCE-COMPLETE`）。
4. **按需查记忆**：`memory_query(mode="l2", card_id="omp-public/concepts/convergence-and-conservation")`。

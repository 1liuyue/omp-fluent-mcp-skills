# 多证据收敛与守恒判断（`references/convergence.md`）

1. **空间离散与稳健预热（Ansys Fluent User's Guide）**：常规算例默认 `Hybrid Initialization` + 直接二阶迎风（必要时开 `HOTR`）；仅在强旋流、大分离或复杂非结构网格初段发散/滞留时，条件触发“一阶迎风短步预热（50–200 步）→ 切回二阶迎风精算”。**硬红线：绝不把一阶迎风结果作为终解**。
2. **禁止单残差判定**：必须联合检查全启用方程残差、质量守恒（常规内流 $\le 0.1\%$）、能量守恒（开启能量时 $\le 1\%$）、关键工程监控量平稳性与非有限数检测；热启动全局缩放残差偏高时须结合边界净通量与残差场综合判断。
3. **诚实缺省语义**：任意必需方程残差缺失或含 `NaN`/`Inf` 绝不判收敛，分别返回 `UNKNOWN` 或 `FAIL`。
4. **规格对账**：调用 `flux_audit(run_dir=..., observed_metrics=...)` 对照 `spec-snapshot.json` 输出机器可审计的达标矩阵（机械上限 `EVIDENCE-COMPLETE`）。
5. **按需查记忆**：详查可调用 `memory_query(mode="l2", card_id="omp-public/concepts/convergence-and-conservation")`。

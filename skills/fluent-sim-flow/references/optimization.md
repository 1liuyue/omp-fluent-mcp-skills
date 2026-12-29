# 把候选筛选与工程推荐分开

先列目标、最小化或最大化方向、硬约束、允许误差、变量范围和预算。冻结同一测量定义与工况；相对方案比较要有守恒、收敛和[网格敏感性](validation.md)依据。基线未证时只能做探索，不以一个 `EVIDENCE-COMPLETE` 推断网格无关或模型正确。

## 两种试验分开建

- **网格选择**：v2 STEP 用 `adaptive_mesh=true`，至少三套同工况不同 `scale` 冷启动候选，湍流冻结 `first_height_limit_m`。按[研究流程](parametric.md)整组执行。查 `mesh_selection` 的试探顺序、实际尺度、排除理由与预算；几何首层上限不证明实测 y⁺。`candidate_budget_exhausted` 就报告不足，不能自行追加。`grids[].metrics` 逐量核末窗、相邻网格差与 GCI；`feedback` 要求续算时，只有计划和余量允许才用 `omp-fluent study feedback <control> --plan <feedback.json>` 派生新研究。`additional_grid_required` 不是扩大预算的许可。
- **参数筛选**：固定可比网格，`sampling` 替代显式 `points`，不混用自适应。给 `method`（`lhs` 或 `sobol`）、`seed`、`count`（Sobol 为二的幂）、输入 `constraints` 和 `goals` 的 `direction`、适用的 `lower` / `upper`。先 `omp-fluent study preview <project_dir> --plan <plan.json>`；记录变量顺序、SciPy 版本、抽样序号、输入剔除与核秒预留，不补抽。预览不能预测联合收敛、实测成本或输出可行性。

## 复核候选

1. `omp-fluent study report <control>` 看 `screening.rejected` 与 `excluded`，区分输入剔除、未算、未收敛、末窗不稳、不可比和输出越限。核 `planned`、`qualified`、`feasible`、`comparable`；不删失败点美化分母。`observed_pareto` 只是在同组可比实算值中的非支配集，`recommendation` 为空不能写成全局最优。区域的 `pareto_minimizing_abs` 按绝对值最小化，不直接套用其他目标方向。
2. 模型对照用 `study models <control> --plan <models.json>` 另冻研究；看 `contrasts` 的可比性，只解释变化因素，差异超过窗口波动也不证明统计显著。代理预测仅供选点，不替代缺失实算。
3. 最终推荐须独立高精度 Fluent 复算，保留原基线与候选 Run，核守恒、关键量、网格和适用的时间步、模型与输入敏感性，说明排序翻转风险。范围仅筛选或预算不足时停在候选清单，列出还缺哪些验证，不声称完成推荐。

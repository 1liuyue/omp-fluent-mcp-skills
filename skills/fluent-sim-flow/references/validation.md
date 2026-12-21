# 验证、壁面 y+、GCI 与实验对账（`references/validation.md`）

1. **壁面 $y^+$ 核验**：调用 `validation_audit(mode="yplus", yplus_values=..., wall_treatment=...)`，按互斥 5 区间统计（标准壁面函数 $30 \le y^+ \le 300$，低雷诺数/SST 精细分离与传热 $y^+ \approx 1$，避开缓冲层禁区）。
2. **严格网格收敛指数（GCI）**：调用 `validation_audit(mode="gci", phi_coarse=..., phi_medium=..., phi_fine=..., r21=..., r32=...)`；仅当单调收敛且表观阶 $1 \le p \le 2$ 时输出 `gci_valid`，否则诚实降级为 `sensitivity_only + UNKNOWN`。
3. **统计口径与均值规范**：定量平均优先采用面积加权或质量流量加权（非裸点算术平均）；计算截面 $RSD$/偏斜度/波峰因数前须显式冻结 `ddof`（`0` 或 `1`）及被平均物理量（轴向分量 vs. 速度幅值）。
4. **现场/实验测点覆盖率与无实测边界**：调用 `validation_audit(mode="field_coverage", planned_ids=..., observed_records=...)`，以 `RMSE`/`MAE`/`NRMSE` 为主验收指标（禁止仅用 Pearson $r$ 验收）；**无目标现场实测数据时 Validation 硬封顶 $\le \text{Level } 2$**，须按 `omp-public/concepts/no-field-data-credibility-standard` 附显式局限声明。

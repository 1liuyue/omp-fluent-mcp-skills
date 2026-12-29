# 从实测场到验证结论

## 先复核来源和守恒

在原 Run 用 `case_inspect(run_dir=r, verify_hashes=true)` 核终解和重载回执。对 v2 或 `regional_solve` 调 `flux_audit(run_dir=r)`，省略 `observed_metrics` 或给 `{}` 才回放登记证据。非空外报值是 `source=caller_supplied`、`exploratory=true`，不能补齐缺证。按检查项报告实测值、单位、限值、`overall_verdict` 与缺口；快照缺失、哈希失配、非有限值或场覆盖矛盾先停。

- 单流体：保持端口流入正、流出负的有符号收支；对齐测面、回流、时间和参考量。无源组分的对流平衡不代表含扩散或体源的总平衡，零注入需要冻结 `species_absolute_tol_kg_s`。热平衡分开列 W 与相对量；v2 相对基准优先用正的 `energy_reference_w`，否则核对适用的壁面热流绝对值之和；绝热混合不能用零分母，两种容差同时声明时均要满足。瞬态还核[库存变化](convergence.md)。
- 区域：分流体回路、各区域、每对界面及全域列账，局部误差不能靠相抵通过。热量流入各侧为正，界面指标 A 到 B 为正。体热源按区且只计一次；有源时缺原生 `without-sources` 不能改用含源 `Net`。闭路核指定截面正反流及非穿透壁通量，不虚构入口。温度应覆盖全部区域，速度压力覆盖流体，固体缺速度不是零。
- 热接触核对实际耦合壁、双侧归属、互为 shadow、面积和逐面热流积分；非共形按父面追溯，排除源接口壳面。复核 `interface_temperature_k` 双侧面积加权温度与 `jump_error_k`，按冻结接触热阻和容差判定。缺侧、部分覆盖或重载映射变化不能验收，整体温差相符不证明局部正确。

## 壁面、截面和测点

- 按壁面合并完整 CFF 分片，使用 `read_cff_face_field_merged`、`extract_wall_yplus_stats`，查全局 ID 覆盖和重复。`validation_audit(mode="yplus", yplus_values=values, wall_treatment=treatment)` 采用实际 `low_re`、`wall_function` 或 `yplus_insensitive`。看 `verdict`、计数、`bands`、`summary` 的中位数和 P95，分壁报告缓冲区与过粗区占比；不要用平均值、少量样本或首层设计代替。负值、缺测和非有限值分别报告，不删坏点后宣称通过。
- 冻结轴向分量或速度幅值、法向、面积或质量流量加权、反向流处理、统计窗口和 `ddof`。非均匀面元不能直接点平均。`field_extract(values=rows, sample_limit=n)` 按行采样但统计全体分量，不是向量模长、面权积分或文件读取器。
- `validation_audit(mode="field_coverage", planned_ids=ids, observed_records=records)` 每条只给 `id`、`simulated`、`field`。核对计划点、重复、遗漏、额外点与逐点误差；近零值另列绝对差。工具不代算整条剖面的 RMSE、MAE、NRMSE；按约定归一化基准另算，不能只用相关性。

## 三网格与独立对照

1. 先确认同物理、同指标、同位置与权重、同求解策略，三套独立系统加密网格有可核实的实际尺度、守恒及连续末窗。先排除迭代散差淹没网格差；局部加密、换模型或两套网格只作敏感性分析。
2. 单量诊断用 `validation_audit(mode="gci", phi_coarse=c, phi_medium=m, phi_fine=f, r21=medium_over_fine, r32=coarse_over_medium)`。后两项为实际特征尺寸比，不是单元数比，不等比时不取平均。按 Python 的 `mode`、`verdict` 和 `reason` 报告。零差、振荡、发散、无有效阶次、参考值近零等 `sensitivity_only` / `UNKNOWN` 不外推。`gci_valid` 才列 `apparent_order_p`、`gci_fine_pct`、`gci_medium_pct`、`asymptotic_ratio`；百分数不再乘百，有效不等于达到目标或置信区间。
3. 正式结论用 v2 `study report`，或区域 `omp-fluent validate-study <document.json> --project <project_dir> --sha256 <摘要>`。查 `members`、`registered_reference`、`selected` 与 `planned`、`group_met`。区域 GCI 分看 `iteration_pairs`、细中网格各自限值及 `meets_limit`，不从单个 GCI 推断全组。实验对照核 `source_type`、单位、目标、允许误差和 `checks`；无核实实验来源时该接口的 `credibility_level` 封顶 2，不是通用评级。按 `omp-public/concepts/no-field-data-credibility-standard` 说明假设、适用域、误差与补测需求，不宣称现场定标。

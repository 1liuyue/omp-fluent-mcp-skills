# 怎样判断该停、还需采样，还是已经失败

先按阶段读 `omp-fluent check-project <project_dir>`、事务预览或 `solve_monitor(run_dir=r)` 的 `convergence_plan`。逐项报实际检查量、限值来源、单位、窗口与预算。Python 按冻结版本生成和回放，不把记忆卡、其他 Run 的阈值或新默认值抄进当前判据。

## 稳态：冻结和可达性

- 核对 `solution.residual_scaling`、`normalize_residuals`、`residual_criteria` 和阶段 `residual_limits`、`residual_sources`。未缩放或附加归一化要逐方程明确阈值；保留用户更严要求并记录依据。实际回读须覆盖启用方程、缩放、归一化、绝对判据及离散格式。不一致先停，不删方程或放宽验收。
- v2 稳态阶段省略 `monitor` 或给 `{}` 启用联合判断；非空 `observables` 替换默认工程量，核全端口质量流率、任务目标和另选 `measurements`。质量加权静压差要两个不同流动端口，按 `role` 减 `reference_role`。热流动看出口温度，混合看独立组分；面积加权、极值、均匀度和工作点需对应报告或留存原场，不能以近似量顶替。区域求解改用[冻结的区域指标](physics.md)。
- `policy=joint` 看 `targets`、`minimum_iterations`、`budget`、`acceptance_possible` 和适用的 `earliest_scheduled_stop`。这是无重置时的可达性，不承诺收敛。`insufficient_monitor_budget` 在冻结前调整预算或说明只做诊断；冻结后不降门槛。v2 仅明确要求原生停止时在规格中将全部稳态阶段 `monitor` 置为 `null`；`native_only` 不证明联合收敛。

## 稳态：解释同窗实测

1. 区分 `diagnosis.source=worker_sample` 的 `solve_job.latest` 与 `last_committed` 的末阶段末批。比对 Job、步号、采样时效、转录和回执；有心跳不代表新样本。重采样只重读同一步，不重复迭代。阶段切换、重启或恢复后重新积累，不拼接旧窗。
2. 按 `reasons`、`residual_failures`、`balance_failures`、`stability` 报限制项、前后窗漂移、窗内极差、`span_iterations` 和 `consecutive`。研究还要各目标的连续存盘窗口；原生监控能阻止提前停止，不能代替缺失的面场。联合达标即按计划停止；`iteration_limit` 是预算用尽，不是通过。
3. 核对 `diagnosis.state`、`signals`、`trend_ready` 和 `evidence` 的步号、方程、端口与极值。`residual:` 为相对该方程限值的比值。`stagnation`、`oscillation`、`divergence` 可共现，不能从残差推断物理周期。`false_convergence` 要给同窗守恒或工程量持续失败证据，只有低残差不能判。保留原始尖峰，注明信号首次出现、持续或解除；`unknown` 或趋势不足不推断。处置见[恢复](recovery.md)。

## 瞬态：分清物理步、内迭代与统计样本

- v2 按阶段有效 `time_mode` 选择。瞬态在项目规格中设 `monitor: null`，给 `time_step_s`、`num_time_steps`、`max_iter_per_step`，按目标设 `transient_monitor`。核 `batch_steps`、`max_inner_iterations`、`burn_in_time_s`、`required_window_s` 和 `required_samples`；`statistical_early_stop=false`。有 CFL 约束时用实际特征速度和最小单元尺度，超预算不启动。不能靠增大内迭代次数代替时间分辨率。
- 看 `solve_monitor.transient`、阶段 `batches`、`solve/time_history.jsonl` 与逐批转录摘要。核实物理步号和 `flow_time_s` 连续、步数与步长一致、每步末方程残差和内迭代，列 `unconverged_steps`。`time_steps_completed` 仅指推进完成；另看 `all_steps_converged`、`stats_window`、`pathology` 和适用的 `spectral_stats`。缺步、非有限值或时间矛盾先停，不能把末步或最后一批当全程。
- 去掉起始过渡后核对样本间隔、有效时长、均值、RMS 和漂移；FFT 需已声明的测量和可解析采样，Strouhal 还需匹配参考尺度。端口方向、库存变化和通量按相同物理时刻与时间格式对账；缺储存项不按稳态填零。
- 适用内流用 `omp-fluent time-step-study <粗步Run> <中步Run> <细步Run> --require-statistics` 复核同初场、同物理时间和对齐采样，分列 `verdict`、`rms_relative_verdict`、`long_window_verdict` 与阻断项。`--common-stride` 只提时钟方案；实际需加密或延长时按[时间研究](parametric.md)另行冻结。

终解按[守恒与验证](validation.md)从落盘证据复核。数值达标、证据完备、物理验证是三个结论。

# 稳态收敛与守恒判断

## 冻结前

1. 确认用户关心的输出、单位、精度、采样位置和计算预算。查 `omp-public/concepts/convergence-and-conservation` 和 `omp-public/concepts/continuity-residual-scaling`。本流程限已支持的稳态压力基单流体工况。
2. 核对 [Fluent 2024 R2 残差设置](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_monitor.html)。默认全局缩放、无额外归一化、绝对判据。连续性、各动量、湍流和独立组分方程从 $10^{-3}$ 起，能量从 $10^{-6}$ 起。局部缩放稳态各方程从 $10^{-5}$ 起。未缩放或额外归一化须逐方程确认阈值。用户有特殊要求时保留并记录理由，禁止沿用其他算例的极低阈值。
3. 常规内流可建议质量失衡不超过 0.1%，传热能量失衡不超过 1%。将确认值写入 `acceptance`。检查每个组分的有符号对流收支，零注入项显式确认绝对容差和单位 kg/s。扩散、体源和封闭域需要另行核算。不可用零分母或缺失数据宣告通过。
4. 新 v2 规格省略 `monitor` 或填 `{}` 即启用联合判断。所有端口监控质量流率。等温单组分关注质量加权静压差，传热关注各出口质量加权温度，混合关注各出口独立组分质量分数。非空 `observables` 会替换默认工程量清单，列全任务所需指标。用户要求面积加权压降、场极值、截面均匀度或泵工作点时，另列可用报告、检查点和离线验证，不能拿其他量代替。
5. 先向用户展示实际判据、依据、可测性和预算。默认每批请求 10 步，至少观察实际跨度 50 步、每窗至少 2 个样本、连续 3 批通过。预算必须覆盖采样窗口。按算例调整前说明理由。`monitor: null` 仅用于明确要求原生停止的独立任务，不能作为联合收敛证据。

## 求解中

- 对照预览和冻结规格核实 `residual_sources`、`residual_limits` 和 `solution.residual_criteria`。核对实际回读的缩放、归一化、绝对判据、方程监控及数值。冲突时停止并说明差异，禁止自行放宽已冻结条件。
- 常规采用 Hybrid 初始化和二阶迎风。强旋流或复杂网格初段确需一阶预热时预先确认切换方案，最终必须二阶。切换阶段、恢复调整和断点重启后重新收集窗口证据。
- 按 [官方收敛判断建议](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_conv_stab.html) 联合检查残差趋势、守恒、流量及工程量。比较前后窗均值漂移与当前窗极差，二者都要小于等于绝对容差加相对容差乘以前窗均值绝对值。
- 查看 `solve_monitor` 的 `solve_job.latest` 或已提交的末批。用 `reasons`、`residual_failures`、`balance_failures`、`stability` 和 `consecutive` 报告当前限制因素、实测值与阈值。达到完整判据后停止。不要固定补算，不得为达标屏蔽方程。研究目标的附加窗口仍须通过。

## 诊断实测曲线

1. 检查来源、作业状态和实际步号。`diagnosis.state` 反映采样决策，`signals` 可同时出现多项。`trend_ready=false` 时残差趋势数据不足。`unknown` 时补查记录。不要用心跳代替新样本。
2. 按每个 `evidence` 项说明方程或端口、步号范围、均值与极值。`residual:` 数值是残差除以该方程阈值。`stagnation` 核对持续超限与平台，`oscillation` 核对反向次数和幅度，`divergence` 检查连续增长及原始错误。不得据此推断物理周期。原始曲线保留尖峰，显示平滑不能进入诊断。
3. `false_convergence` 指只看残差会提前停算的风险。列出同一失败项连续次数和实际误差。守恒项可先触发，工程量漂移与极差须等稳定窗口完整。后续若恢复，注明风险解除。只有残差时拒绝判断此项。
4. 查看 `diagnosis.memory.recommended_ids` 和 `status`，按原 Run 打开相关卡片。按[恢复规则](recovery.md)处理，诊断不改变验收门槛。研究目标不通过或步数耗尽时以最后的实际停止原因为准。

## 停止后

重载并核对通量与目标量。到达预算上限记 `iteration_limit`，缺少证据记 `UNKNOWN`，遇非有限值按异常处理。调用 `flux_audit(run_dir=..., observed_metrics={})` 对照冻结规格，报告数值收敛、守恒与独立物理验证。机械裁决最多 `EVIDENCE-COMPLETE`，人工独立签发 `Physical PASS`。

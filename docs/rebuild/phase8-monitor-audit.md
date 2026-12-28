# 稳态联合早停与瞬态内迭代的官方文档核对

2026-12-28。实机为 Fluent 2024 R2 SP0。本机安装 `ansys-fluent-core 0.45.1`，用包内 `ansys/fluent/core/generated/v242/solver/settings.py` 核对可用对象和名称。在线 PyFluent 稳定版的生成 API 此次显示 v261。在线文档可用于核对概念和调用方式，24.2 的接口路径和状态仍须以本机为准。

## 判断

**联合检查方向合理。每 10 步一次、窗口跨 50 步、连续 3 批和质量不平衡 0.1% 均为这次项目配置。** 800 是最大稳态迭代数。平台在各批结束时检查残差、守恒和流量、压降稳定性，仅凭残差无法断定工程量已经稳定。该策略和 Fluent 原生报告收敛条件的采样频率与计算公式有差异，不能互称等价。

|核查项|官方说明|项目实现与局限|
|---|---|---|
|稳态频率|[2024 R2 §36.12](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_calc.html)和[2025 R2 §37.12](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/flu_ug/flu_ug_sec_solve_calc.html)说明残差报告间隔默认是 1，影响残差检查频率。报告定义另行判断。|[分批执行](../../src/pyfluent_mcp_compat/backends/monitored.py)每次向 `iterate` 传入剩余预算和批长的较小值。本次批长 10，日志保留逐迭代残差，端口量在批末采样。每批迭代数和 Fluent 的 Reporting Interval 是两个独立参数。|
|监测和停止|[2024 R2 §36.15](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_monitor.html)及 [PyFluent equations](https://fluent.docs.pyansys.com/version/stable/api/solver/_autosummary/settings/equations_1_item.html)区分监测、是否参与残差早停、绝对限值。|平台在受监测稳态段临时关闭各指定方程的 `check_convergence`，保持 `monitor`，自行判断是否继续。项目按[冻结设置](../../src/pyfluent_mcp_compat/backends/steady.py)核验全局缩放、未归一化和绝对限值。六方程均采用 0.001，未推广到能量方程、局部缩放或其他模型。|
|逐迭代数据|[PyFluent Using monitors](https://fluent.docs.pyansys.com/version/stable/user_guide/monitors.html)示例在一次 `iterate(iter_count=10)` 中通过 `register_callback` 逐步接收数据，处理重复行。|现有在线联合判定通过批末读取和事务 Worker 发布，未部署逐步回调。离线逐步复核校验重叠行后排重。回调收到一行数据也不能替代边界通量、事务与终解回读。|
|报告定义|[2024 R2 §36.16](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_convergence_conditions.html)及 [PyFluent convergence_conditions](https://fluent.docs.pyansys.com/version/stable/api/solver/_autosummary/settings/convergence_conditions.html)支持指定检查时机、全部或任一条件。原生报告按当前值与若干既往值的最大相对偏差判定。|[平台窗口](../../src/omp_platform/convergence/window.py)比较前后半窗均值偏移、极差及各自容差。连续三次达标后结束。项目未把它作为原生条件写回 Fluent，也未按该公式宣称原生报告收敛。|
|残差历程|[2024 R2 §36.21](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_conv_stab.html)、[2025 R2 §37.22](https://ansyshelp.ansys.com/public/Views/Secured/corp/v252/en/flu_ug/flu_ug_sec_solve_conv_stab.html)和[2026 R1 §37.23](https://ansyshelp.ansys.com/public/Views/Secured/corp/v261/en/flu_ug/flu_ug_sec_solve_conv_stab.html)建议结合积分量，检查残差持续下降或保持低位，举例观察 50 步或更多。全局缩放的连续性残差还受早期迭代影响。|平台的最短 50 步跨度用于工程量稳定性。当前三次批末通过仅覆盖两个批间隔。不得将其解释成连续 50 次残差低于阈值。监测通过仍需结合残差趋势和独立网格验收。|
|瞬态|[2024 R2 §36.13](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_calc_time.html)、[2026 R1 §37.13](https://ansyshelp.ansys.com/public/Views/Secured/corp/v261/en/flu_ug/flu_ug_sec_solve_calc_time.html)与 [PyFluent dual_time_iterate](https://fluent.docs.pyansys.com/version/stable/api/solver/_autosummary/settings/dual_time_iterate.html)区分物理步数和每步内迭代上限。达到判据可提前推进物理时间。|[瞬态路径](../../src/pyfluent_mcp_compat/backends/transient_runner.py)保留原生内迭代停止。每步上限 50 并不要求执行 50 次。手册提及的 5 至 10 次是调节时间步的经验指导。若绝大多数物理步仅迭代一次，应复核阈值敏感性和时间分辨率。单步停止不能判定整窗均值、RMS 和自相关通过。|

## 管网 B 三档实测

按[逐步回执](phase8-iteration-trace.json)和[终解复审](phase8-steady-v4.md)对照。每个转录文件绑定台账中的 SHA-256，逐批剔除内容相同的起始记录，检查迭代连续性和六个残差列。240 个批次中扣除 237 行重叠值，得到 2,400 次实际迭代。三档均未出现六项残差同时达标的迭代。

各档设置审计在建模后、阶段开始、阶段结束和终解重载时均读到六项检查开启。历史中途切换没有即时回读证据。[历史检查点核查记录](phase8-monitor-audit.json)覆盖当时留存的 93 组检查点。三组初始化和三组末段保存的 `residuals/settings` 中各方程对应布尔位与三个终解一致，87 组中间保存则为相反值。这与源码的切换顺序相符。内部字段是交叉证据，不能替代现场 API 回读。B 粗档先前已清理的 8 组不作推断。

## PyFluent 回调

本机 PyFluent 0.45.1 的 `MonitorsManager` 提供 `register_callback`、`get_monitor_set_data` 和 `unregister_callback`。离线回放可检查客户端接收、排重和注销流程。实时 gRPC 流和回调内中断求解仍需另行验证。

## 修复范围

先读取所有相关方程的监测和检查状态。临时关闭后立即逐个复核，设置过程中发生异常时尝试恢复所有已触及的方程。恢复后再次回读。包含周期保存、异常保存和收尾的受监测稳态分段在写检查点前恢复开关，下一段在事务启动后才重新切换。每次切换在 `methods.steady_residual_switches` 保存阶段、批次及核实的状态。保留原有迭代预算、联合条件及独立瞬态路径。未改旧检查点或终解。

## 离线回归

- 双故障测试覆盖求解或部分写入先失败、恢复又失败的路径。保留主异常供事务判定硬停或崩溃，通过异常链保留清理失败原因。故障注入仅用离线测试。
- 本机最终 Suite A 五项通过。911 项中直接通过 910 项。仅重复的 `test_pyfluent_6_case_offline_demo_suite_executes_cleanly` 因已有独立演示门禁而在单测中跳过，解除跳过开关后单独复跑通过。

## 缩短判断间隔的影响

[监测配置](../../src/omp_platform/tx/spec_fields.py)允许 `batch_iterations=1`。用恒定、完全平衡的合成通量测试[窗口控制器](../../src/omp_platform/convergence/window.py)。保持最小跨度 50 步，迭代预算 800，假设残差自始至终为限值的一半。下表给出离线判定边界。

|每批步数|连续通过次数|第一、最后一次通过间隔|最早可停步数|
|---:|---:|---:|---:|
|10|3|20|80|
|1|3|2|53|
|1|21|20|71|

原设置在第 60 步首次有 6 个点覆盖 50 步，随后需在 70、80 步再通过。若总预算恰好 71 步，最后 1 步也算一批，因此[最小可行预算](../../src/omp_platform/convergence/criteria.py)显示 71。逐步检查时，直接沿用 3 次会缩短连续验证的时间。21 次仅保持原先首末间隔，窗口内采样密度、极差和采样开销都会变化。未改冻结条件。

## 运行中如何查进度

`solve_monitor` 接受当前 Run 的 `run_dir`，查询不触发求解。新字段从冻结设置和最近的批次记录计算。另对 1,596 组不同批长、窗口宽度、连续次数、跨度和预算的合成样本逐批回放，最早停止位置和连续确认跨度均与预览相符。求解进行期间，监测数据随 Worker 发布的批次更新。尚未接入 PyFluent 逐迭代流式回调。

- `convergence_plan` 同时出现在方案预览和监测结果中。稳态的 `minimum_iterations` 是最小可行预算，`earliest_scheduled_stop` 是当前批次安排中一切顺利时的首个可停位置，`confirmation_span_iterations` 是该位置所需连续达标的首末间隔。工程量超限、恢复重置或另设的研究条件会推迟停止。瞬态分列物理步数、单步及总内迭代上限和统计窗要求。
- `transient.progress` 按阶段累计物理步、实际内迭代、未收敛步数、预热后的有效采样时刻、还缺的点数和已覆盖时间。样本和跨度充足时可查看 `half_windows` 的前后半窗均值、脉动 RMS 及均值漂移。单档均值检查不验收 RMS，始终标注 `rms_convergence_assessed=false` 和 `advisory_only=true`。不据此缩短三档之间预定的共同物理时窗。
- `transaction_status` 与 `job_state` 分开显示。对 `rolled_back` 仅解释历史工作量，`remaining_steps` 不能用作续算起点。读取时对同一份历史文件字节计算哈希和解析，在一个数据库快照中检查当前任务、事务、各批发布记录及最新样本。文件写入中或记录不一致时不报告可用进度。正式验收另验转录、终解和跨档结果。

对第七阶段 C 的三个已完成时间档分别回放 54 批。物理步数依次为 324、648、1,296，实际内迭代依次为 329、649、1,296。原终解统计未包含半窗 RMS。对每档 8 个响应的前后半窗独立作时间插值和梯形积分，48 个半窗的均值和脉动 RMS 与本次回放相符（相对容差 1e-11，绝对容差 1e-13）。恒定入口流量旧回执的均值漂移为 5.55e-17 kg/s，当前恒值积分路径返回 0，同一入口的半窗均值和容差也有浮点舍入差异，其余原有指标相符。旧回执没有改写。

## 触发内存预算时如何取证

运行中的 `peak_sampled_rss_bytes` 只覆盖最近一次成功发布批次之前的预算检查。新版本在求解事务内触发内存上限时，将触发读数计入求解保护器峰值，并在 `transactions.error_json.memory_budget` 中记录 `limit_bytes` 与最近最多 4 次检查。最后一项是用于拦截的原始读数。每次记录经过时间、进程树和独立 MPI 进程组各自的进程数、RSS 和合计。检查次数不等于求解批次，每次求解也可能有多次资源检查。未增加额外的进程扫描或迭代样本。

已用离线故障注入核对普通求解与分段求解的已验证回滚和未验证回滚路径。未验证回滚仍冻结写入。内存限额保持不变。

## 一次内迭代的复核

[Fluent 2024 R2 瞬态设置](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_calc_time.html)允许在内迭代达到上限前推进到下一物理步。[PyFluent 的双时间步接口](https://fluent.docs.pyansys.com/version/stable/api/solver/_autosummary/settings/dual_time_iterate.html)中 `max_iter_per_step` 是上限。下述转录格式来自本机 24.2 SP0 的实测。其他输出格式、稀疏报告或外部求解器须另行核实。

[转录解析](../../src/omp_platform/post/trn_parser.py)在给定单步上限时核对完整残差行、同一步内迭代号、剩余量和步间回显。同一转录内的回显必须匹配上一末行。一个新转录开头若有满预算行，只能核对它与下一行的编号关系。每个声明收敛的物理步还须匹配最后一次有效迭代的收敛消息，并核对每个方程的残差限值。若收敛消息之后出现残缺数字行、重复残差列、回显不一致、漏行或预算冲突，会记录 `iteration_evidence_errors`。[运行器](../../src/pyfluent_mcp_compat/backends/transient_runner.py)拒绝发布该批，[离线复核](../../src/omp_platform/post/solve_evidence.py)也拒绝将其作为已验证的成功或失败步。转录不完整单独标明，无法由此判定物理发散。

|数据范围|批数|物理步|实际内迭代|只迭代一次的步数|
|---|---:|---:|---:|---:|
|第七阶段 C 三档|162|2,268|2,274|2,265|

## 统计窗未满时的在线诊断

通过 [solve_monitor](../../src/omp_platform/post/transient_progress.py) 查询本任务数据库已经发布的批次。无需再次启动 Fluent。这些字段只说明当前观测记录，不能单独触发停算、正式资格或物理验收。

- `mean_iterations_per_step` 为累计内迭代总数除以已完成物理步数。`single_iteration_steps` 给出仅凭各批总数可确定的范围。一个批次有 n 个物理步、m 次内迭代，每步上限为 c。额外的 m−n 次迭代最多可分给 min(n, m−n) 步，最少须分给 ⌈(m−n)/(c−1)⌉ 步。c = 1 时每步只能执行一次。内步收敛另行检查。逐步精确计数以转录为准。
- `partial_half_windows` 在预热后至少有 4 个有效观测点、窗口还未达到计划要求时显示已观测段前后半窗的均值、脉动 RMS 和均值绝对漂移。按物理时间平分，中点插值，梯形积分。随观测段延长，中点也会移动。预览不含容差或通过标记。达到样本及跨度要求后才使用 `half_windows`。存在未收敛批次时不预览受影响的窗口。
- `correlations` 在至少 8 个等间隔、步内收敛的预热后采样点上，复用[采样诊断](../../src/omp_platform/convergence/sampling.py)的自相关估计。原序列和相对时间均值的平方偏差序列分别给出一阶滞后相关、有效样本估计和积分时间尺度。累加在首个非正自相关处截断。恒值序列、非均匀采样或样本不足不填零。有效样本数是诊断估计，不能解释成独立观测计数或置信区间。

## 跨批回显和无回显时的迭代号

同一瞬态阶段从第二批起，[运行器](../../src/pyfluent_mcp_compat/backends/transient_runner.py)和[离线复核](../../src/omp_platform/post/solve_evidence.py)都把上一批已核实的末行传给[转录解析器](../../src/omp_platform/post/trn_parser.py)。批首若有满预算回显，迭代号及逐方程残差必须与上批末行一致。无论是否打印回显，每次有效迭代都须在上一有效号上加一，跨物理步和批次同样适用。阶段首批没有上批末行可比，若有初始回显，只能核对其与第一条有效行的编号关系。回显及其收敛提示均不计入新步。

离线复核同时核对历史里的 `repeated_initial_rows`。旧回执缺该字段时仍逐行检查转录，回显数不补零。[合成回归](../../tests/test_transient_batch_boundary.py)覆盖回显值和编号不符、无回显时重号或跳号、回显数不符，以及运行器在发布异常批次前拒绝该批。此类错误表明转录证据不足，不能推断求解器发散。

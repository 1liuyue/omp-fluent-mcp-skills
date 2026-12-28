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

## 六档实测

由[逐步回执](phase8-iteration-trace.json)和[终解复审](phase8-steady-v4.md)对照。每个转录文件绑定台账中的 SHA-256，逐批剔除内容相同的起始记录，检查迭代连续性和六个残差列。453 个批次中扣除 447 行重叠值，得到 4,530 次实际迭代。

- C 中档第 504 步首次六项同时达标，连续至 530 步。平台在 510、520、530 做联合判断。与第一次仅残差达标相比相差 26 步，缺少 504 步的完整工程量，不能据此判定这 26 步可省。最后 50 步中 23 步超限，最大残差比前十步均值 1.16213，后十步 0.94982。按原项目判据保留联合停止，不能据此认证物理收敛。
- 其余五档没有同时满足六项限值的迭代。C 细档批末最低比为 1.8153，逐步最低比为 1.8135。末 50 步首、末各十步均值分别为 2.04895 和 2.81375，简单增加步数缺少依据。
- 各档设置审计在建模后、阶段开始、阶段结束和终解重载时均读到六项检查开启。历史中途切换没有即时回读证据。复核 121 组存留检查点，六组初始化和六组末段保存的 `residuals/settings` 中各方程对应布尔位与六个终解一致，109 组中间保存则为相反值。这与源码的切换顺序相符。内部字段是交叉证据，不能替代现场 API 回读。B 粗档原先已清理的 8 组不作推断。

## PyFluent 回调核对

本机核实 `MonitorsManager` 的注册、读取和注销接口。用下述实机试验的两份转录校验哈希后，在离线环境把六列残差按记录顺序送入本机 PyFluent 0.45.1 的监测管理器，模拟输入端，调用 `register_callback`、`get_monitor_set_data` 和 `unregister_callback`。收到 21 行，重复的第 10 步六列相同，去重后恰为 1 至 20 步，末值与终解回执相同。该结果验证客户端数据处理。未连接实时 gRPC 流，也未测试回调内中断求解。

## 修复范围

先读取所有相关方程的监测和检查状态。临时关闭后立即逐个复核，设置过程中发生异常时尝试恢复所有已触及的方程。恢复后再次回读。包含周期保存、异常保存和收尾的受监测稳态分段在写检查点前恢复开关，下一段在事务启动后才重新切换。每次切换在 `methods.steady_residual_switches` 保存阶段、批次及核实的状态。保留原有迭代预算、联合条件及独立瞬态路径。未改旧检查点或终解。

## 修复后四核实机复核

[核查记录与原件哈希](phase8-monitor-audit.json)列出历史存档计数和新试验的四个事务。新试验继承 C 粗档的 36,811 单元网格与判据。仅将迭代上限改为 20 并将分段保存间隔改为 1 批，以覆盖一次中途保存。初始化检查点没有迭代号，记录为 `null`。

- 两批各 10 步，按批次记录到 `suppress@0 → restore@1 → suppress@1 → restore@2`。第 10 步首批有 4 条压力出口回流警告，触发异常保存。第 20 步达到迭代上限。两个分段回执与终解的切换记录相符。纯周期保存分支由自动测试覆盖。
- 三对 CAS/DAT 均通过 `checked_checkpoint`，终解另经 `verified_solution(..., verify_fields=True)` 和重载回读。四份 CAS 的相应开关位均为开启。建模后、阶段开始、阶段结束和终解重载均读到六方程的 `monitor=true`、`check_convergence=true`、`absolute_criteria=0.001`。本次仅检验开关和保存行为，不计为收敛、网格无关性或盲测通过。
- 双故障测试覆盖求解或部分写入先失败、恢复又失败的路径。保留主异常供事务判定硬停或崩溃，通过异常链保留清理失败原因。这项补丁在实机试验后加入，故障注入仅用离线测试。
- 本机最终 Suite A 五项通过。911 项中直接通过 910 项。仅重复的 `test_pyfluent_6_case_offline_demo_suite_executes_cleanly` 因已有独立演示门禁而在单测中跳过，解除跳过开关后单独复跑通过。

## 缩短判断间隔的影响

[监测配置](../../src/omp_platform/tx/spec_fields.py)允许 `batch_iterations=1`。用 C 粗档的设置和恒定、完全平衡的合成通量测试了[窗口控制器](../../src/omp_platform/convergence/window.py)。保持最小跨度 50 步，迭代预算 800，假设残差自始至终为限值的一半。以下为离线判定边界，不是流场预测。

|每批步数|连续通过次数|第一、最后一次通过间隔|最早可停步数|
|---:|---:|---:|---:|
|10|3|20|80|
|1|3|2|53|
|1|21|20|71|

原设置在第 60 步首次有 6 个点覆盖 50 步，随后需在 70、80 步再通过。若总预算恰好 71 步，最后 1 步也算一批，因此[最小可行预算](../../src/omp_platform/convergence/criteria.py)显示 71。逐步检查时，直接沿用 3 次会缩短连续验证的时间。21 次仅保持原先首末间隔，窗口内采样密度、极差和采样开销都会变化。未改冻结条件。

## 瞬态时钟和失败样本

[历史核查记录](phase8-monitor-audit.json)中的 `partial_transient` 来自另一份旧中档 C 网格（94,316 单元）。这是已回滚的长窗诊断试验。按时间步 0.003 s，每 2 步记录端口量，预热 0.324 s，分析窗 3.15 s。合计 1,158 物理步。每步最多 50 次内迭代，57,900 是理论上限。当前实现按预定物理时间取样供多档比较，整窗统计在阶段结束时计算。

核实台账、历史文件和全部 86 份转录的哈希与步序。到 0.516 s 共 172 个物理步，其中 171 步迭代一次，1 步迭代四次，合计 175 次。末次残差相对各自限值的最大比值介于 0.37759 和 0.85663。若将六项限值收紧十倍，这 172 个原始末状态无一满足，实际收紧后需要多少迭代仍须另测。

最后一批记录的采样内存峰值为 4,486,873,088 字节。下一次预算检查采得 6,342,848,512 字节，超过 6,000,000,000 字节上限，事务已回滚。既有记录不能定位到具体进程。预热后仅有 33/526 点，覆盖 0.192/3.15 s。没有终解，不用于判定统计收敛或时间步无关性。

## 运行中如何查进度

`solve_monitor` 接受当前 Run 的 `run_dir`，查询不触发求解。新字段从冻结设置和最近的批次记录计算。另对 1,596 组不同批长、窗口宽度、连续次数、跨度和预算的合成样本逐批回放，最早停止位置和连续确认跨度均与预览相符。求解进行期间，监测数据随 Worker 发布的批次更新。尚未接入 PyFluent 逐迭代流式回调。

- `convergence_plan` 同时出现在方案预览和监测结果中。稳态的 `minimum_iterations` 是最小可行预算，`earliest_scheduled_stop` 是当前批次安排中一切顺利时的首个可停位置，`confirmation_span_iterations` 是该位置所需连续达标的首末间隔。工程量超限、恢复重置或另设的研究条件会推迟停止。瞬态分列物理步数、单步及总内迭代上限和统计窗要求。
- `transient.progress` 按阶段累计物理步、实际内迭代、未收敛步数、预热后的有效采样时刻、还缺的点数和已覆盖时间。样本和跨度充足时可查看 `half_windows` 的前后半窗均值、脉动 RMS 及均值漂移。单档均值检查不验收 RMS，始终标注 `rms_convergence_assessed=false` 和 `advisory_only=true`。不据此缩短三档之间预定的共同物理时窗。
- `transaction_status` 与 `job_state` 分开显示。对 `rolled_back` 仅解释历史工作量，`remaining_steps` 不能用作续算起点。读取时对同一份历史文件字节计算哈希和解析，在一个数据库快照中检查当前任务、事务、各批发布记录及最新样本。文件写入中或记录不一致时不报告可用进度。正式验收另验转录、终解和跨档结果。

在已回滚的样本上回放，得到 172 步、175 次内迭代、缺 493 点，事务状态为 `rolled_back`。另对第七阶段 C 的三个已完成时间档分别回放 54 批。物理步数依次为 324、648、1,296，实际内迭代依次为 329、649、1,296。原终解统计未包含半窗 RMS。对每档 8 个响应的前后半窗独立作时间插值和梯形积分，48 个半窗的均值和脉动 RMS 与本次回放相符（相对容差 1e-11，绝对容差 1e-13）。恒定入口流量旧回执的均值漂移为 5.55e-17 kg/s，当前恒值积分路径返回 0，同一入口的半窗均值和容差也有浮点舍入差异，其余原有指标相符。旧回执没有改写。

## 触发内存预算时如何取证

运行中的 `peak_sampled_rss_bytes` 只覆盖最近一次成功发布批次之前的预算检查。新版本在求解事务内触发内存上限时，将触发读数计入求解保护器峰值，并在 `transactions.error_json.memory_budget` 中记录 `limit_bytes` 与最近最多 4 次检查。最后一项是用于拦截的原始读数。每次记录经过时间、进程树和独立 MPI 进程组各自的进程数、RSS 和合计。检查次数不等于求解批次，每次求解也可能有多次资源检查。未增加额外的进程扫描或迭代样本。

已用离线故障注入核对普通求解与分段求解的已验证回滚和未验证回滚路径。未验证回滚仍冻结写入。该改动没有改变内存限额，无法补回旧任务未记录的分项数据，也未确定旧任务内存跃升的原因。

## 一次内迭代的复核

[Fluent 2024 R2 瞬态设置](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_calc_time.html)允许在内迭代达到上限前推进到下一物理步。[PyFluent 的双时间步接口](https://fluent.docs.pyansys.com/version/stable/api/solver/_autosummary/settings/dual_time_iterate.html)中 `max_iter_per_step` 是上限。下述转录格式来自本机 24.2 SP0 的实测。其他输出格式、稀疏报告或外部求解器须另行核实。

以独立四核复算的第 1 批为例。初始迭代号 660、剩余 50 的一行是回显。661 行的剩余数为 49，Fluent 提示 661 收敛。第 2 步开头再次打印 661 行和收敛消息，此时剩余数恢复为 50。接下来 662 至 664 的连续性残差都超过 0.001，直到 665 才低于限值并有对应的收敛标记。实际工作量为 1 加 4 次。解析时既不能把回显加到实际迭代数中，也不能拿它的提示让新步通过。

[转录解析](../../src/omp_platform/post/trn_parser.py)在给定单步上限时核对完整残差行、同一步内迭代号、剩余量和步间回显。同一转录内的回显必须匹配上一末行。一个新转录开头若有满预算行，只能核对它与下一行的编号关系。每个声明收敛的物理步还须匹配最后一次有效迭代的收敛消息，并核对每个方程的残差限值。若收敛消息之后出现残缺数字行、重复残差列、回显不一致、漏行或预算冲突，会记录 `iteration_evidence_errors`。[运行器](../../src/pyfluent_mcp_compat/backends/transient_runner.py)拒绝发布该批，[离线复核](../../src/omp_platform/post/solve_evidence.py)也拒绝将其作为已验证的成功或失败步。转录不完整单独标明，无法由此判定物理发散。

按哈希复核五组共 443 份转录，覆盖 2,830 个物理步、2,842 次实际内迭代以及 2,830 行初始回显。逐批重放均与原有时间历史相符。此处计数包括时间上重叠的独立试验，不能拼接用于统计。

|数据范围|批数|物理步|实际内迭代|只迭代一次的步数|
|---|---:|---:|---:|---:|
|第七阶段 C 三档|162|2,268|2,274|2,265|
|旧网格长窗首次尝试，已回滚|86|172|175|171|
|相同设置独立复算的前 195 批|195|390|393|389|

复算的前 86 批与回滚前对应样本的物理步、解析残差、通量、库存和端口响应一致。两次均使用四核。该检查未改变正在运行的 Worker，未验收跨核一致性、长窗 RMS 或实验精度。

## 统计窗未满时的在线诊断

通过 [solve_monitor](../../src/omp_platform/post/transient_progress.py) 查询本任务数据库已经发布的批次。无需再次启动 Fluent。这些字段只说明当前观测记录，不能单独触发停算、正式资格或物理验收。

- `mean_iterations_per_step` 为累计内迭代总数除以已完成物理步数。`single_iteration_steps` 给出仅凭各批总数可确定的范围。一个批次有 n 个物理步、m 次内迭代，每步上限为 c。额外的 m−n 次迭代最多可分给 min(n, m−n) 步，最少须分给 ⌈(m−n)/(c−1)⌉ 步。c = 1 时每步只能执行一次。内步收敛另行检查。逐步精确计数以转录为准。
- `partial_half_windows` 在预热后至少有 4 个有效观测点、窗口还未达到计划要求时显示已观测段前后半窗的均值、脉动 RMS 和均值绝对漂移。按物理时间平分，中点插值，梯形积分。随观测段延长，中点也会移动。预览不含容差或通过标记。达到样本及跨度要求后才使用 `half_windows`。存在未收敛批次时不预览受影响的窗口。
- `correlations` 在至少 8 个等间隔、步内收敛的预热后采样点上，复用[采样诊断](../../src/omp_platform/convergence/sampling.py)的自相关估计。原序列和相对时间均值的平方偏差序列分别给出一阶滞后相关、有效样本估计和积分时间尺度。累加在首个非正自相关处截断。恒值序列、非均匀采样或样本不足不填零。有效样本数是诊断估计，不能解释成独立观测计数或置信区间。

实机第 292 批读到 584 个物理步、587 次内迭代。由批次合计推得只迭代一次的步数在 582 到 583 之间。预热后 239 个点覆盖 1.428 s，两个出口流量的均值有效样本分别约为 9.21、9.05。以独立的 NumPy 中点插值和梯形积分核对出口流量及压降的前后半窗均值、RMS 和漂移，全部相符。八个端口量的相关估计均与原有采样诊断一致。此时还缺 287 个采样点，不能宣布均值或 RMS 已经收敛。

另将前述五组转录中的独立复算延长到第 292 批，按各自的每个历史前缀查询，共 540 次。371 次具备半窗统计条件，11,872 个均值及 RMS 数值与独立插值积分一致（相对容差 1e−10，绝对容差 1e−12）。以直接自相关求和核对 4,212 个可辨识的有效样本数，与频域算法一致（相对容差 1e−8）。每次转录里的单迭代步数均落在按批估计的上下界内。不合并不同试验的物理时间。

## 跨批回显和无回显时的迭代号

同一瞬态阶段从第二批起，[运行器](../../src/pyfluent_mcp_compat/backends/transient_runner.py)和[离线复核](../../src/omp_platform/post/solve_evidence.py)都把上一批已核实的末行传给[转录解析器](../../src/omp_platform/post/trn_parser.py)。批首若有满预算回显，迭代号及逐方程残差必须与上批末行一致。无论是否打印回显，每次有效迭代都须在上一有效号上加一，跨物理步和批次同样适用。阶段首批没有上批末行可比，若有初始回显，只能核对其与第一条有效行的编号关系。回显及其收敛提示均不计入新步。

离线复核同时核对历史里的 `repeated_initial_rows`。旧回执缺该字段时仍逐行检查转录，回显数不补零。[合成回归](../../tests/test_transient_batch_boundary.py)覆盖回显值和编号不符、无回显时重号或跳号、回显数不符，以及运行器在发布异常批次前拒绝该批。此类错误表明转录证据不足，不能推断求解器发散。

对已结束的 `replay-time-c-dt1` 只读重放。核验冻结规格、重载回执、时间历史及 579 份转录的哈希，578 个批间衔接均通过。共 1,158 个物理步、1,161 次有效内迭代、1,158 行回显，末迭代号为 1,821。全部物理步的收敛提示与末行残差符合冻结条件。此次未重新求解或复核场文件，也未评定三档时间步无关性。

# 第十二阶段 · 从中文内流工况到独立三档网格

本流程面向已有单一流体实体的三维等温不可压管网。支持圆形端口、按坐标给定的法向速度入口、共同表压出口、恒物性和 SST k-omega。完整示例从三个文件开始，分别提供任务、STEP 和数值设置。运行前固定三者及索引原始字节的 SHA-256。路径相对 `--root`，不查找其他项目。

## 输入

`interpretation=engineering_zh` 只接受以下受限中文句式。首句声明模型与目标。条件可换行、可用中文句号分隔。每个入口各用一行，顺序决定 feed 编号。坐标和物性均为 SI。STEP 长度单位允许 mm、cm、m，需与文件一致。入口定位不唯一、物性缺失、标点或单位无法识别、附加要求无法理解或给了两份物性时均停止。程序不会自行猜测漏写的数值。示例只演示句式。

```text
请用 SST k-omega 计算三维等温不可压管网的压降和分流比。
STEP 为单一流体实体，长度单位为 mm。
密度为 998 kg/m³，动力黏度为 1e-3 Pa·s。
湍流强度为 5%，湍流黏度比为 10。
入口中心为(-0.01, -0.03, 0) m，法向流入速度为 1 m/s。
入口中心为(0.01,-0.03,0) m，法向流入速度为 2 m/s。
其余 2 个圆形端口均为出口，表压为 -12.5 Pa。
```

`settings.json` 给出粗网格及计算预算。示例与真实 STEP 的匹配须另行核验。

```json
{
  "passage": {
    "kind": "network", "tolerance_m": 1e-6, "layers": 4,
    "growth": 1.2, "size_ratio": 0.26, "rim_segments": 28
  },
  "residual_limit": 0.001, "iterations": 100,
  "first_height_m": 0.00003, "target_p95": 0.9,
  "max_refinements": 2, "max_cells": 300000,
  "resources": {
    "max_cores": 2, "max_ram_gb": 5.0,
    "min_free_disk_gb": 4.3, "max_wall_seconds": 1000
  }
}
```

设计索引如下。把占位摘要替换为实际 SHA-256。历史任务如果没有给出完整数值且原来已冻结全部工况，可在 `role=regression` 下使用 `interpretation=archived_controls`。此时 `settings` 指向完整的历史配置，任务原文仅供追溯。本轮 B、C 由这个途径建网。受限中文解析另经合成 STEP 集成测试。此入口不进行盲测登记、揭盲或独立实验判定。

```json
{
  "version": 1, "role": "development", "interpretation": "engineering_zh",
  "prompt": {"path": "source/task.md", "sha256": "<task>"},
  "step": {"path": "source/domain.step", "sha256": "<step>"},
  "settings": {"path": "source/settings.json", "sha256": "<settings>"},
  "refinements": [{"ratio": 1.4}, {"ratio": 1.96, "surface_factor": 1.02}]
}
```

两次细化比都相对于粗档。层数和端口圆周段数乘该比后向上取整。以粗档增长率的层数幂为常量求新增长率，再用粗档总厚度反算新首层高度。表面尺寸比为粗档值除以细化比再乘显式修正量，默认修正量为 1。求解前仍需实测相邻等效尺度比至少为 1.3。设置中的首层高度和 y+ 目标不能替代求解后的壁面实测。

## 操作次序

1. `omp-fluent workflow design INDEX --root ROOT --request-sha256 INDEX_PIN`。程序核验哈希、单位、实体、全部端口并给出预算建议，返回三档计划、`plan_sha256` 和实时资源建议。资源建议不参与计划摘要。
2. `omp-fluent workflow build INDEX --root ROOT --request-sha256 INDEX_PIN --plan-sha256 DESIGN_PIN --output ROOT/trial`。输出位置必须新建，末级名称须适合项目命名。按工作站槽串行建网，在每档前后检查预算。每个项目都用原有登记和冻结流程，生成独立的 `RunStore`。全部通过复查后才写出 `campaign.json` 和摘要。中途失败保留已写文件供查错，下次使用新目录。命令不会激活权限或求解。
3. 逐档执行 `omp-fluent mesh-check MESH --dimension 3 --profile internal-steady-rans --cores N --inventory`。将标准输出的 UTF-8 JSON 保存到索引对应的 `native` 新路径。检查网格摘要、正交质量、扭曲度、体积、包围盒以及各区分区总数。`N` 记录请求核数，各流体分区的实际单元数另行核验。
4. `omp-fluent workflow plan ROOT/trial/campaign.json --root ROOT --request-sha256 CAMPAIGN_PIN`。计划核对设计、三份输入与快照、几何和数值规则、原生质量、导出四面体等体积比、棱柱与表面误差。成功后获得新的 `PLAN_PIN`，和第二步的设计摘要分开保存。
5. `omp-fluent workflow schedule CAMPAIGN --root ROOT --request-sha256 CAMPAIGN_PIN --plan-sha256 PLAN_PIN --disk-reference RELATIVE_RUN`。仅读取下一档，参考 Run 必须明确指定、已完成且物理和文件类型适于空间估算。首次使用新类别且没有参考时，需先走已有的单 Run 流程取得实际用量。检查频繁保存情形、RAM、磁盘余量和独立激活的权限。调度结果记录所需动作，缺少权限返回退出码 2。空间预测不包含外部求解器暂存、重试或其他写入者，不等同于预留。
6. 只有完成带外授权并核准计划后，才可将上一步的 `schedule` 改为 `advance`，另加 `--run-id ID`。一次仅处理计划中的下一个 Run。复用现有的求解提交、预览、工作站槽、磁盘复核和事务 Worker，已排队的同一作业不会再次提交。挂起、未知中断、授权或任务变化及需恢复的作业均须先处理。完成时复核终解。该入口不重试失败作业，不清理文件，不签发物理通过。自动清理仍由已有的受控求解和交付权限管理。
7. 初次三档索引的 `time_steps` 为空。用 [`workflow steady`](phase12-steady-review.md) 诊断三档稳态结果并明确选择可用终解。用 [`workflow restart`](phase12-network-restart.md) 生成同一初值的一组二阶瞬态项目及**新**索引，保留原设计和原索引。已有瞬态可用 `prepare-time-step` 进一步细化。进入瞬态前核对初始场和单元数。按[三维内流复审](phase12-network-review.md)执行 `plan`、`replay`、`verify` 和独立实验门禁。

`complete_for_plan` 只说明当前索引列出的 Run 已有核验过的终解。时间步、统计、网格与实验是否合格仍须查验复审报告。启动新求解依赖有效的带外 Grant，`Physical PASS` 留给带外人审。

## 2026-12-28 实机复核

两组均沿用已知归档工况，原生四分区逐档核对。下表为 Fluent 24.2 SP0 读出的最低正交质量。中间两轮是离线诊断，详见[核心修复记录](phase9-core-repair.md)。

|组别|初次粗、中、细|最终粗、中、细|实测相邻网格尺度比|
|---|---|---|---|
|B|0.06967、0.06606、0.08084|0.15409、0.16000、0.16000|1.3815、1.3808|
|C|0.09672、0.07209、0.04883|0.16250、0.16087、0.16021|1.3656、1.4328|

初次六档均失败，两个计划均被拒绝。最终六档均达到原生门槛，最大扭曲度 0.86381 以内。已独立核对 12 份原生回执、24 个网格文件和六份最终计划成员。最终报表列出的最低核心等体积比经导出坐标重算，全部达到 0.16。核数只确认本次检查的实际分区。原生清单存在时会校验各区计数、包围盒和体积，旧回执缺清单时无法证明分区。两份质量图均按 85 mm 单栏导出，图表数据逐点回读，已目检彩色与灰度校样。图中没有连续色标。

以下为首轮调度预检时的状态，两组当时均计划先做四核粗档稳态。按同工况历史稳态回执估算，B 在常规和高频保存下分别需增加约 97 和 788 MB，C 约 56 和 459 MB。预留空间 4.3 GB。两次 `schedule` 仅报告缺少独立激活的 `solve` 权限，均未排队。成功调度路径用隔离测试核对提交和 Worker 调用。该次预检未启动求解。后续四核实算与此处的权限拦截回执分开登记。两组既有算例不计作陌生盲测。旧版终解和复审包不能移到新网格冒充新结果。见[设计与调度回执](phase12-network-setup.json)。

## 验证范围

本轮 Suite A 五项通过。876 项单测中 875 项直接通过。唯一跳过的 `tests.test_p6_viz_and_demos.TestP6VizAndDemos.test_pyfluent_6_case_offline_demo_suite_executes_cleanly` 由 9 案专项演示覆盖，关闭跳过开关后已单独复跑通过。回归包括中文输入缺项、冲突和单位、数值上下溢、真实 STEP 三档建网、计划摘要变化、部分构建失败、邻接单元保护、换腔上限、导出精度、分区不一致、作业状态、权限变化及同源重启。新建网格要求回读导出核心最低等体积比，低于 0.16 时不能进入调度。

## 工作站内存与磁盘预留

启动时按字节比较系统可用物理内存、其他活跃槽位预留、本次启动估算及系统余量。预检和实际启动使用同一计算。系统余量默认 1 GB，即 1,000,000,000 字节。工作进程环境变量 `OMP_FLUENT_MIN_AVAILABLE_RAM_GB` 可提高余量。小于 1、空值或非有限数会阻断。该设置不修改任何冻结规格。

启动估算取 2.2 GB 与每核 0.95 GB 加每单元 1,200 字节两者的较大值，有任务上限时最多取该上限。四核、94,316 单元、上限 6 GB 且无其他槽位预留的任务，启动估算为 3,913,179,200 字节，至少需 4,913,179,200 字节可用内存。预检给出 `min_available_ram_gb`、扣除预留后的 `effective_available_ram_gb` 和短缺字节 `admission_shortfall_bytes`。

运行时每次资源检查直接读取系统可用内存，不再扣减槽位预留。低于余量报 `host_memory_reserve_breached`，记录触发时的可用字节和预留字节，按事务中止与回滚规则处理。任务进程树和所属 MPI 进程的 RSS 上限仍独立检查。采样点之间或长时间阻塞调用中的瞬时变化可能漏检。启动估算不保证求解峰值。

磁盘预检在按字节比较后再显示 GB。仅在已完成并取得相应权限的 Run 上按依赖清理旧分段。恢复状态已冻结时阻断清理。若恢复策略保留了最佳回滚点，清理会保护该组文件。每组删除前重新检查作业、恢复状态、已登记文件与依赖，发生变化即中止。[六档清理与复核](phase8-steady-v4.md#第二次清理与独立复核)列出删除范围和复验结果。

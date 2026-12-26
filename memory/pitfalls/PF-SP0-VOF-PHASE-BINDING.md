---
id: omp-public/pitfalls/PF-SP0-VOF-PHASE-BINDING
kind: pitfall
title: PF-SP0-VOF-PHASE-BINDING
stage: [L3, L4]
tags: [pitfall, multiphase, vof, sp0, phase, material, cutoff, backflow]
summary: SP0 的 VOF 主次相不能按域编号或名称顺序推断。用活动体积分数方程和出口回流设置交叉核对，再检查逐区材料与实际物性。隐式和显式截断值同值时保留映射待确认。
applies_to: [all]
severity: blocker
symptom_patterns:
- vof_phase_binding_unverified
- vof_phase_order_mismatch
- ambiguous_defaults
- vof_thread_zone_mismatch
code_patterns:
- vof_native
- vof_cutoff
- backflow_volume_fraction
auto_action: inspect_vof_phase_evidence
---

## 现象

在 Fluent 24.2 SP0 Build 10192 上重载双相 VOF 时，相域名称、域 ID、相序索引和实际材料各自独立。单相 Case 也可能存有 VOF 的默认变量。入口或出口可能为多个相保留了未激活的体积分数值。即使体积分数之和为 1，也无法证明两相采用了不同的材料。

## 从原始网格建模

SP0 Build 10192 的双相 `change_phases_names` 在本次实测中先接收次相、再接收主相。建立新相域后，必须用活动方程和出口活动状态再次核对。相域材料使用动态子菜单 `set_domain_properties.phase_domains.<phase>.material`，先回答 `yes` 再传材料名。以相域记录、各流体区的相线程和 Data 常物性字段为准。进入多相模式后，旋转参考系和壁面动量等设置要从 `phase['mixture']` 读取。切换稳态隐式 VOF 可能自动改动压力速度耦合方式，按冻结规格回读。

SP0 保存 Case 时可能把没有被任何网格面引用的节点槽坐标清零。源文件仍须精确匹配 SHA-256。比较 Case 几何时按面节点索引收集实际使用的坐标，排序后比对全部数值，并独立核对区域、连接、单元数、形心选区和体积。不能靠放宽包围盒误差解决。

### 初始体积分数

在 SP0 中，两种寄存器都曾在 `calculate_patch` 时返回 `0 cells marked`。区域与寄存器同时传入也可能改写整个区域。仅凭寄存器属性匹配、命令成功或两相之和为 1 无法确认填充位置。用相域名关联 CFF 分片并逐格核对盒内外目标，同时校验分区体积。

`custom_field_functions.define` 需要两个带引号的字符串。自定义场函数的数字必须写为普通小数。实机保存的 `Cortex Variables` 中出现过将 `1e-30` 解析为 `1 - 30` 的语法树。公式只能由编译器根据冻结坐标与分数生成，拒绝外部表达式。

当原生场函数按坐标判别时，临近边界的单元可能和有向面几何积分的选择不同。对固定网格可从原始单元形心求每个切分面的相邻内外投影，使用严格位于两者之间的可表示中点。必须在执行前逐面、逐格证明选区完全相同，无法证明时拒绝执行。原始几何边界和验收标准保持不变。

逐单元材料动力黏度符合预期，仍可能在标准初始化和重载时出现湍流黏度比限幅。单独记录限幅比与单元数，进入迭代前复核湍流初值。

## 复核方法

先用 `vof-native-check` 对比冻结规格与 Case/Data。仅在确认 VOF 激活、两相且未启用全相求解时，检查唯一 `vf-<相名>` 方程和压力出口唯一活动的体积分数条件是否指向同一次相。不得将读取失败解释为未激活。回流组成按相名核对，主次相顺序单独判定。

按网格区域 ID、区域名与相域 ID 核对 `Thread Variables` 中的流体材料，再用 `SV_DENSITY` 和 `SV_MU_LAM` 全分片核对常物性。文件记录与实时设置分开保存。活动会话的材料字段不可读时保留未确认。

只有在隐式形式确认后才比较 `vof/implicit-low-limit`。若与显式默认值相同且缺乏独立证据，保留 `ambiguous_defaults`。禁止用显式滤波设置代替隐式模型截断值，也不能从初始化文件中最小正体积分数反推限值。

## 受控差异验证

24.2 SP0 Build 10192 的通用汇总可能省略截断值。先读 `results.report.multiphase_summary(verbosity_option="detailed")` 独立的 `- Volume Fraction Cut-Off` 行，区分过滤器和速度限值。静态生成模块缺失的动态子菜单，可在已启用隐式 VOF 的会话中检查。仅在独立授权、已预览的零步副本上经 `volume_fraction_parameters.volume_fraction_cutoff` 验证基准、减半、恢复及重载。专用汇总、隐式 RP 与各态 Case 须同时跟随，三个相近的限值须完整且不变。确认范围限于对应构建和该隐式路径。

原始零步 Case 已保存编译后的自定义场函数。重新初始化时直接复用经哈希确认的函数，并再次逐格核验。重复定义同名函数会报错。SST 限幅用混合相单元场 `SV_MU_T / SV_MU_LAM` 和原生限值核对，勿调高上限掩盖不合适的初值。

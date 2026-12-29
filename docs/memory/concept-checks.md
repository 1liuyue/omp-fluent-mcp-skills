# 工程概念和公式核验记录

[返回记忆库](../../memory/README.md) · [按问题查询](how-to-use-memory.md) · [数值与排版回归测试](../../tests/test_memory_concepts.py)

本轮以 Fluent 2024 R2（v242）的 User's Guide、Theory Guide 与当前仓库实现为依据。公共库从 84 张增至 90 张，其中概念卡从 18 张增至 24 张，另有 15 张选型、启发式、配方、预设和契约卡，以及 51 张踩坑卡。保留现有编号。数量可用 `python scripts/check_memory.py` 复核。

本次核对覆盖近壁、网格、边界条件、时间步和参考量等主题。手册中的数值按原适用条件使用，项目判定按冻结条件和实测证据复验。算例数字是可复算的教学示例。本次未运行 Fluent，未逐项重现历史踩坑。

## 新增和深化的内容

| 工程问题 | 可直接查询的记忆 | 关键区别和核验来源 |
| --- | --- | --- |
| 同样是 SST，首层要多细 | [y⁺ 与壁面处理](../../memory/concepts/yplus-wall-treatment.md) | [常规 RANS 与 LES](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_turb_choosing.html)看近壁处理和整体分辨率。[Transition SST](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_turb_sst_grid.html)明确建议最大值与增长率。项目 P95 无法替代最大值 |
| 首层达标，边界层是否仍可能太薄 | [棱柱层设计](../../memory/concepts/prism-layer-design.md) | [手册 §4.18.1](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_turb_near_wall_overview.html)强调层内实际分辨率。[项目估算与反馈](../../src/omp_platform/meshing/feedback.py)另查层数上限、双侧间隙和实测面数权重 |
| 粗糙度与加密是否冲突 | [粗糙壁](../../memory/concepts/wall-roughness.md) | [手册 §4.18.5](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/x1-5720008.164.html)区分虚拟移壁与粗糙高度受限。先查近壁组合是否支持，再判断加密影响 |
| 网格质量超过手册建议，为什么仍不能开算 | [质量指标与算例](../../memory/concepts/mesh-quality-standards.md) | [手册 §6.2.2](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_GridQuality.html)区分最小正交质量和特定网格偏斜度的通用建议。项目预设逐项比较未舍入值 |
| 入口和出口的参数能否照抄 | [入口湍流与尺度](../../memory/concepts/turbulence-intensity.md)、[压力与回流](../../memory/concepts/pressure-boundaries.md) | [手册 §7.4](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_bcs_sec_bound_cond.html)与[实际字段映射](../../src/pyfluent_mcp_compat/backends/shared_physics.py)对照。区分百分数与比例、直径与长度尺度、总压与静压、流入与回流总温 |
| 热流闭合，界面温度为什么不同 | [热接触](../../memory/concepts/thermal-wall-interface.md) | [区域收支](../../src/omp_platform/post/regional_balance.py)以流入各区域为正。用热阻和共同面积检查温跳，区别于相邻单元中心温差 |
| 每步都收敛，波动为何消失 | [时间步与采样](../../memory/concepts/transient-time-step.md) | [手册 §36.13](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_calc_time.html)区分时间格式。分别检查步长误差、采样混叠和统计时长 |
| 力相同，为什么阻力系数不同 | [参考值与二维深度](../../memory/concepts/force-reference-values.md) | [手册 §41.13](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_ReferenceValues.html)与[测量契约](../../src/omp_platform/tx/measurements.py)对照。先核对受力方向和展长，再核对分母 |

另核对了[任务与签核契约](../../memory/contracts/verdict-and-grant-boundary.md)。[门禁记录](../../src/omp_platform/store/run_store.py)和[签核资格](../../src/omp_platform/post/gates.py)按本次证据判定。移除旧的人工带外令牌流程说明，保留任务停止点、几何双签核和未决事务冻结。

## 后续值得单独建卡的问题

按对结论的影响及现有覆盖程度排序。下列是补充建议，尚未作为独立规则进入检索。

| 优先级 | 缺口 | 建卡时应给出的反例与证据 |
| --- | --- | --- |
| 高 | [密度模型](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_density.html)与[浮力设置](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_bcs_sec_operating.html) | 低 Ma、强温差或组分变化时如何选密度律。并列物性适用温区、重力方向、操作密度和压力基准，检查静止柱的压差与寄生流动 |
| 高 | [非共形接口](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_grid_nonconform.html)与区域连通性 | 两面总面积接近但局部不重合。列出相交面积、两侧各自覆盖率、未重合子区角色及法向通量，区分有意留壁与意外封堵 |
| 中 | [压力速度耦合](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_uns_solve_pvel_1.html)与[空间离散选型](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_choose_disc.html) | 将压力基的 SIMPLE、SIMPLEC、PISO、Coupled 与密度基路线分开。按稳态或瞬态、网格倾斜、内存与收敛症状说明比较方法，不从发散信号直接推导改参指令 |

## 怎样查到拆分后的内容

| 要解决的问题 | 现在查哪里 | 与过去用法的关系 |
| --- | --- | --- |
| 各方程应该监控到什么水平 | [残差判据](../../memory/concepts/residual-convergence-criteria.md)、[瞬态判断](../../memory/concepts/transient-convergence.md) | 单列缩放条件与时间步口径。平台的趋势诊断阈值见[离线验证](../../demo/README.md) |
| 某个截面的测点浓度均匀吗 | [截面 RSD](../../memory/concepts/section-uniformity-rsd.md) | 合并烟道畸变、示踪剂和离散格式卡中重复的标准差与权重说明 |
| 入口湍流度和局部脉动有什么关系 | [湍流强度](../../memory/concepts/turbulence-intensity.md) | 从烟道畸变卡拆出，多负荷配方引用同一套假设 |
| 结果对加密是否敏感 | [三网格 GCI](../../memory/concepts/grid-convergence-index.md) | 从无实测可信度卡拆出，分别说明数值误差和实验确认 |
| 当前网格能否进入求解 | [指标定义](../../memory/concepts/mesh-quality-standards.md)、[工况预设](../../memory/presets/mesh-profiles.md)、[放行条件](../../memory/contracts/mesh-to-solve.md) | 五种项目预设的完整限值表集中在放行契约，与项目代码逐项比对 |

## 容易改变结论的差异

- **流向与测点**。三维角度要保留轴向分量的正负。圆环测点用面积二等分半径。核对 [EPA Method 1 第 11 节](https://www.epa.gov/sites/production/files/2017-08/documents/method_1_3.pdf)和[英国环境署测量平面指南](https://www.gov.uk/government/publications/monitoring-stack-emissions-measurement-locations/monitoring-stack-emissions-measurement-locations)时，应分别应用各自的角度定义与判据。
- **数值残差与物理守恒**。单元失衡绝对值之和与带符号的边界净流量用途不同。核对 [Fluent 残差监控](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_solve_monitor.html)和[表面积分](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_compute_surfint.html)时，先记录缩放方式和流向。
- **近壁与网格**。首层全厚与质心距离的二倍关系取决于层形。分区阈值及缺失数据裁决对照[项目计算函数](../../src/omp_platform/physics/scales.py)。预设和多面体检查分别对照[网格指标](../../src/omp_platform/meshing/h5_audit.py)和[原生质量裁决](../../src/omp_platform/meshing/quality.py)。
- **流量与示踪剂**。CFD 截面积分是数值参考。声路投影、几何弦长和速度权重分别核查。示踪剂反推须区分注入前后、质量与摩尔基准。依据见[声道积分](../../memory/concepts/ultrasonic-quadrature-weights.md)及[稀释法](../../memory/concepts/tracer-gas-dilution-method.md)。
- **报告准确度**。相关系数平方与预测决定系数可能不同。敏感性包络、GCI 和标准不确定度不能直接互换。参考 [NASA 网格收敛教程](https://www.grc.nasa.gov/www/wind/valid/tutorial/spatconv.html)和[剖面误差卡](../../memory/concepts/velocity-profile-validation-metrics.md)。

标准公开范围页只能支持适用范围说明。未逐条获得全文依据的选型门槛和仪表布置分级不作为 ISO、ASTM 或 ASME 的强制条款。正式合规评定应按采用版本的完整条款执行。

## 公式如何检查

按 [GitHub 数学表达式语法](https://docs.github.com/en/get-started/writing-on-github/working-with-advanced-formatting/writing-mathematical-expressions)整理数学块。长公式单独成段，表格保留列名、数值和单位。自动测试检查定界符、花括号、未转义的百分号和可能拆开表格的竖线。

早期整理在本地 Chrome 中使用 MathJax 3.2.2 排版，抽查了流向角、RSD、GCI、声道积分。本轮离线测试复算棱柱层和入口湍流示例，检查 y⁺ 统计反例、网格门禁边界与中英文问题的首条命中。GitHub 网页和其他阅读器的字体、行宽和数学支持可能不同。

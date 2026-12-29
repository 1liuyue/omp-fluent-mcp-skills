# OMP Fluent 渐进式工程记忆库（`memory/`）

[首页](../README.md) · [安装指南](../docs/getting-started/README.md) · [使用指南](../docs/usage/README.md) · [通用 Prompt 库](../docs/prompts/README.md) · [Demo 演示](../demo/README.md) · [Skills 技能](../docs/skills/README.md)

本目录是公共指南卡和踩坑卡的规范源，随软件分发，命名空间为 `omp-public/*`。`omp-fluent memory index` 按当前范围动态列出有效卡片，不提交 `index.json`。维护者可用 `python scripts/check_memory.py` 单独核对公共库数量和格式。**卡片提供建议，Python 按本次冻结规格、任务范围和实测证据作决定。** 推荐、采纳和候选都不改变设置、权限或裁决。

- [按阶段浏览 Fluent 24.2 SP0 / PyFluent 踩坑卡](../docs/memory/pitfalls-catalog.md) · [全部公共踩坑卡源文件](pitfalls/)
- **学习如何用自然语言查询与扩充记忆**：[记忆库使用与经验沉淀指南 →](../docs/memory/how-to-use-memory.md)
- [概念与公式核验记录](../docs/memory/concept-checks.md)列出拆分后的卡片、核对依据与适用范围。
- [卡片元数据格式](schema/card-frontmatter.schema.json) · [个人与项目覆盖规则](../docs/memory/how-to-use-memory.md#哪些记忆会被看到) · [候选隔离与晋级](../docs/memory/how-to-use-memory.md#候选隔离与晋级)

---

## 先选记忆范围，再记录经验

| 内容 | 写到哪里 | 何时生效 |
| --- | --- | --- |
| 通用概念、选型依据、启发式规则、配方、预设与契约 | 本目录对应分类，`omp-public/*` | 纳入公共库后按阶段与工况检索 |
| 跨项目的个人偏好 | 当前配置文件旁的 `memory/`，`user/*` | 使用该配置时 |
| 当前项目的测点、区域命名与统计约定 | 项目自己的 `memory/`，`project/<slug>/*` | 显式指定该项目或通过校验的关联 Run 时 |
| 待复核的报错或恢复经验 | 项目私有 `memory/candidates/`；独立任务用独立隔离区 | 不检索、不覆盖、不打包。具名复核后才能晋级，模拟证据不得晋级 |

同名卡并存。替换上游卡须显式写 `overrides`；涉及版本时，`base_version` 必须匹配有效上游的 `version`，并提供非空 `rationale`。仅双方均无版本的旧卡兼容原显式覆盖。不要为让覆盖生效而删除版本。

公共卡的 `omp-public/` 后缀对应本目录内的 Markdown 相对路径（去掉 `.md`）。发版前运行 `python scripts/check_memory.py`：随包目录内的私有草稿、备份、嵌套候选或漏打包的卡都会使检查失败。不要把未审内容放进这些目录，也不要用链接把其他库接进来。

```text
请把【指定资料或本次结论】与现有卡片对照，说明适用条件、证据、归属层和拟替换的卡号。
只读或仅规划时止于建议。要求保存时，只写指定范围，保留来源、反例和必要的单位。
新踩坑先脱敏隔离，剔除项目标识、绝对路径、许可端点与凭据。不要自行发布候选。
写后核对有效卡号、检索范围和冲突，分别报告已生效的规则与待审候选。
```

---

## 一、核心概念与核验标准（`concepts/`，24 张）

**近壁网格的查阅顺序**。先按[模型与壁面处理](concepts/yplus-wall-treatment.md)定首层，粗糙壁另核[兼容性](concepts/wall-roughness.md)。再算[层数和总厚度](concepts/prism-layer-design.md)，查[网格质量](concepts/mesh-quality-standards.md)与[放行条件](contracts/mesh-to-solve.md)。有解后按壁区核对实测分布和目标量。手册建议、冻结限值与本次实测应分列。

| 记忆卡片 | 内容简介 |
| --- | --- |
| [按方程和缩放方式选择残差判据](concepts/residual-convergence-criteria.md) | 先核对激活方程、全局或局部缩放、额外归一化和实际阈值，再联合检查守恒与工程量。 |
| [瞬态内迭代和时间统计如何分开判断](concepts/transient-convergence.md) | 区分时间步内求解误差、时间离散误差和统计采样误差。稳态窗口不能跨时间步套用。 |
| [瞬态时间步长、库朗数与输出采样间隔](concepts/transient-time-step.md) | 区分隐式时间精度、显式稳定性与主涡解析区的 CFL，检查步长和采样间隔能否分辨目标频率。 |
| [Fluent 连续性残差的定义、缩放与诊断](concepts/continuity-residual-scaling.md) | 压力基求解器对各单元质量失衡取绝对值后求和。全局缩放参考前五次迭代的最大绝对值。区分全局缩放、局部缩放和额外归一化，再核对边界通量与监控量。 |
| [如何联合判断收敛、质量守恒与能量平衡](concepts/convergence-and-conservation.md) | 将所有启用方程的残差、质量与组分收支、能量平衡和目标量稳定性一起审查。统一通量正负号与归一化基准，区分稳态和瞬态。 |
| [无量纲数与物理模型简化条件](concepts/dimensionless-simplification-criteria.md) | 根据特征长度、速度、密度和物性估计 Re、Ma、Ri、Gr、Pr 与 Ra。区分低马赫数与恒密度条件，说明项目采用的浮力筛查阈值。 |
| [烟道截面的偏流角、回流和旋流检查](concepts/duct-flow-distortion-metrics.md) | 区分三维流向角与皮托管零位旋转角。保留轴向速度符号，单列回流和停滞点。按适用测量方法核验截面，速度和浓度 RSD 另查截面均匀性。 |
| [圆形截面等面积布点与探杆插入深度](concepts/equal-area-traverse-method.md) | 测点取等面积环的面积二等分半径。区分距圆心半径、距最近壁面的距离与从同一侧插入的深度。实际点数、测量位置和近壁调整按指定方法核查。 |
| [皮托管与超声波流量计的布置偏差](concepts/flowmeter-layout-error-evaluation.md) | 同截面 CFD 积分作为数值参考。按点位、声路投影和仪表权重计算模拟流量，区分采样偏差、探头响应、时间差算法与现场测量误差。 |
| [三网格收敛指数 GCI 与网格敏感性](concepts/grid-convergence-index.md) | 用相同物理条件下的三套系统加密网格估计表观阶和细网格 GCI。区分百分数与比例，检查渐近范围。振荡、发散或参考值过小时仅报告敏感性。 |
| [网格质量指标、极值和坐标单位](concepts/mesh-quality-standards.md) | 对照正交质量、偏斜度、纵横比和流道分辨率建议。区分单元类型、多面体合成指标、原生测量与离线诊断。 |
| [边界层网格的层数、增长率、总厚度与狭缝检查](concepts/prism-layer-design.md) | 从首层算到末层，核对层内实际单元数、核心过渡、局部截断和双侧间隙。 |
| [操作压力、表压、总压与压力出口回流](concepts/pressure-boundaries.md) | 区分压力基准与压力种类，按流向核对背压、回流总温与组分。 |
| [共轭传热的耦合壁、薄壁热阻与界面温跳](concepts/thermal-wall-interface.md) | 区分壁温取样位置、热流率与热流密度，按热阻和符号检查双侧能量闭合与温跳。 |
| [升阻力系数、力矩参考点与二维深度](concepts/force-reference-values.md) | 从有量纲结果复算系数，核对受力方向、参考面积与长度、参考动压和展长。 |
| [没有现场实测时，仿真结论能支持哪些决策？](concepts/no-field-data-credibility-standard.md) | 按用途检查输入、数值误差、对照证据与结论稳定性。明确缺失的现场数据和适用范围，不能单靠网格收敛、理论关联式或模型间一致性宣称现场验证通过。 |
| [截面平均、回流处理与原始数据保护](concepts/postprocessing-averaging.md) | 区分面积加权、绝对质量流量加权、单向流出平均与带符号净输运。质量分数与摩尔分数使用相应通量。可视化平滑不能改写原始极值和积分。 |
| [截面均匀性与相对标准偏差 RSD](concepts/section-uniformity-rsd.md) | 测点样本、离散总体与面积加权截面使用不同分母。声明采样方式、权重、速度分量和浓度基准。均值接近零时停用 RSD。 |
| [示踪气体稀释法的流量反算与混合检查](concepts/tracer-gas-dilution-method.md) | 守恒式区分注入前与注入后流量。质量分数配质量流率，摩尔分数配摩尔流率或同基准气体体积流率。核查背景、干湿基、实际取样偏差、湍流施密特数及浓度 RSD。 |
| [入口湍流强度估算与流场脉动统计](concepts/turbulence-intensity.md) | 按入口条件选尺度或黏度比，核对强度单位、湍动能、耗散率及转捩前缘衰减。 |
| [圆管多声道积分的 Gauss-Jacobi 与 OWICS 权重](concepts/ultrasonic-quadrature-weights.md) | 区分 Jacobi 原始权重、弦长系数与速度权重。给出对称平行弦的节点、换算公式和四声道数值对照，核查均匀流响应与实际仪表修正。 |
| [速度剖面的误差、相关性与确认不确定度](concepts/velocity-profile-validation-metrics.md) | 用同位置的模拟值与实测值求 RMSE、MAE、偏差和最大绝对误差。明确 NRMSE 分母，区分 Pearson 相关系数的平方与预测 R²，传播不确定度时考虑相关性。 |
| [壁面 y⁺、首层网格高度与壁面处理](concepts/yplus-wall-treatment.md) | 按模型与壁面处理选 y⁺，区分 y*、首层中心距与全厚。核对转捩最大值、LES 三向网格和项目分位数筛查。 |
| [粗糙壁的等效砂粒高度、粗糙度常数与首层约束](concepts/wall-roughness.md) | 核对粗糙壁兼容性、无量纲砂粒高度分区及加密时粗糙效应是否改变。 |

---

## 二、选型决策树、启发式规则、配方、预设与契约（15 张）

| 分类 | 记忆卡片 | 内容简介 |
| --- | --- | --- |
| **选型 (`selectors/`)** | [管道流场预调查与测流布置筛选](selectors/flow-preinvestigation-iso16911.md) | 按匹配测点比较不同负荷的归一化速度剖面、半径两侧均值比和波峰因数。说明双侧 t 分位数及百分数换算，区分项目预筛与 ISO 16911-2 正式判定。 |
| **选型 (`selectors/`)** | [三种受控网格路线如何选](selectors/meshing-method-selector.md) | 从输入类型、几何、单元预算和可用软件选择网格生成或导入路线。Gmsh 的离线生成与 Fluent 转换分别核查，外部网格按支持格式导入。 |
| **选型 (`selectors/`)** | [湍流模型和近壁策略怎么选](selectors/turbulence-model-selector.md) | 结合流态、分离、曲率、传热目标和可用网格选择模型。区分稳态均值、非稳态统计和平台当前能执行的路线。 |
| **启发式 (`heuristics/`)** | [根据工程问题选择监控量](heuristics/convergence-monitor-selection.md) | 先明确决策量、位置、单位与容差。端口流率之外，再按工况选择压差、温度或独立组分质量分数。 |
| **启发式 (`heuristics/`)** | [按实测步数核验稳定窗口](heuristics/convergence-stability-window.md) | 用真实迭代号检查跨度，同时限制两窗均值漂移与后窗极差。窗口未满、达上限与联合通过分别报告。 |
| **启发式 (`heuristics/`)** | [残差停滞时核查哪些证据](heuristics/residual-stagnation-diagnosis.md) | 同一方程持续超限而变化很小才提示停滞。检查缩放、守恒、目标漂移和主导方程，再核对冻结恢复计划。 |
| **启发式 (`heuristics/`)** | [区分持续振荡、单次尖峰与衰减](heuristics/residual-oscillation-diagnosis.md) | 按方程或未稳定的工程量检查重复反向、幅度和衰减。排查采样与边界影响，保留原序列，不自动切换求解方法。 |
| **启发式 (`heuristics/`)** | [残差达标后如何识别假收敛风险](heuristics/false-convergence-diagnosis.md) | 所有残差已达标，但同一守恒项或已具备稳定窗口的监控量连续 3 批未通过，提示仅按残差停算会有风险。 |
| **启发式 (`heuristics/`)** | [初始化、离散格式与预热后的验收](heuristics/discretization-warmup-and-stat-conventions.md) | 按冻结计划选择初始化和离散格式。一阶预热用于改善初场，切回目标格式后重新检查残差、守恒与目标量稳定性。截面统计口径需保持一致。 |
| **启发式 (`heuristics/`)** | [求解发散诊断与有界单变量恢复矩阵](heuristics/divergence-recovery-matrix.md) | 发散恢复严格遵循“每次只改一个主变量 + 检查点前置 + 硬边界立即停机 + 禁降验收标准”。 |
| **配方 (`recipes/`)** | [Ansys Fluent 2024 R2 多负荷与参数化设计点（Parametric Study）配方](recipes/fluent-multi-load-parametric.md) | 基于 Fluent 2024 R2 第 46 章规范的多负荷参数化设置配方：明确 3 种初始化模式、预建后处理面/报告、开启 Write Data 与 CFD-Pro 并发限制。 |
| **配方 (`recipes/`)** | [零许可离线 Case/Data 快速巡检配方](recipes/offline-case-data-inspection.md) | 只读核对 Run、STEP、HDF5 网格、场统计和日志，不启动 Fluent。 |
| **预设 (`presets/`)** | [物理工况网格质量预设（MeshProfile）](presets/mesh-profiles.md) | 按工况和网格路线选预设，区分质量门槛与路线支持。 |
| **契约 (`contracts/`)** | [网格质量达到什么标准才能转入求解？](contracts/mesh-to-solve.md) | 按冻结预设、实测极值和当前交接回执核查。只要求建网时止于验收，不能因达标自动开算。 |
| **契约 (`contracts/`)** | [任务范围、证据完整性与物理签核](contracts/verdict-and-grant-boundary.md) | 按委托范围自主执行。区分单项机械检查、当前客观证据和完整物理签核资格。 |

---

## 三、Fluent 24.2 SP0 / PyFluent 踩坑免疫卡（`pitfalls/`）

按阶段查找现象和处理依据，再核对卡片的 `applies_to` 与当前环境。历史验证不能证明本次操作可用。

- [几何与网格前处理](../docs/memory/pitfalls-catalog.md#mesh)：非 ASCII STEP 乱码、`BREP_WITH_VOIDS` 耦合壁、Watertight 参数缓存与多流道命名、FTM 死区与单位、`AddChildToTask` 静默失败、正交四边形 $\sqrt{2}$ 纵横比、ASCII `.msh` 面朝向与区段 ID。
- [物理模型、边界条件与多组分](../docs/memory/pitfalls-catalog.md#physics)：压力出口回流组分键名、混合密度、列表赋值、多相、辐射、凝固拼写、轴对称改名、周期边界 `-shadow` 和多层壳体初始化。
- [PyFluent API、求解与参数化](../docs/memory/pitfalls-catalog.md#api)：接口变更、离散格式赋值、监控早停、内部面质量流率符号、面平均返回 `None`、切换求解器、参数化工作目录与 SI 单位。
- [后处理、HDF5 场读取、可视化与日志](../docs/memory/pitfalls-catalog.md#post)：Windows GBK 日志乱码、`vtkFLUENTCFFReader` 读 2D `SV_Y` 错位、多分片面场长度、Rake 1000 点上限与矢量图伪影。

---

## 四、按仿真阶段选择记忆

[查看自然语言用法](../docs/memory/how-to-use-memory.md) · [对比排气纯流场与组分输运的六阶段召回](../demo/basic-flow-heat-mixing/04-species-transport/README.md)

- **什么时候推荐？** 环境体检、创建计算记录和切换阶段时，系统按 L0–L5 的工作目标和已知工况默认推荐最多 5 条常规摘要。立项、求解、复核另附与收敛有关的摘要。受监控求解出现停滞、振荡或假收敛风险时，还会[按异常自动查卡](../demo/README.md)。AI 根据来源、适用条件与匹配原因选读正文。仅复核已有结果时可直接提问，无需切换阶段。
- **怎样检索？** `memory_query` 的 `l0`、`l1`、`l2` 分别取目录、摘要、正文，与仿真阶段分开。`pitfalls` 查报错，`history` 查指定 Run 的记录。混合检索结合中文短语、中英文别名、标签与本地稀疏向量。先按适用版本和明确工况排除冲突卡，再核对正文。
- **怎样追溯？** 区分推荐、声明取舍、恢复回读和隔离候选。只有 MCP `report_build` 在交付条件满足时才可能从本 Run 的恢复证据自动提取候选。单纯查卡、离线复核或生成普通报告都不会触发提取。

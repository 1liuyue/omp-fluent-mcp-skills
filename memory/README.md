# OMP Fluent 渐进式工程记忆库（`memory/`）

[首页](../README.md) · [安装指南](../docs/getting-started/README.md) · [使用指南](../docs/usage/README.md) · [通用 Prompt 库](../docs/prompts/README.md) · [Demo 演示](../demo/README.md) · [Skills 技能](../docs/skills/README.md)

本目录收录 **77 张公共工程记忆卡**（**33 张规范指南卡 + 44 张 Fluent 24.2 SP0 踩坑免疫卡**），统一使用 `omp-public/*` 命名空间。运行时由 `MemoryStore` 按仿真阶段（`L0–L5`）动态按需召回，不提交静态 `index.json`，既省 Token 又避免索引漂移。

- **查看全部 44 张踩坑免疫卡明细**：[Fluent 24.2 SP0 / PyFluent 踩坑免疫卡全索引 →](../docs/memory/pitfalls-catalog.md)
- **学习如何用自然语言查询与扩充记忆**：[记忆库使用与经验沉淀指南 →](../docs/memory/how-to-use-memory.md)
- [概念与公式核验记录](../docs/memory/concept-checks.md)列出拆分后的卡片、核对依据与适用范围。
- **卡片元数据契约**：[card-frontmatter.schema.json](schema/card-frontmatter.schema.json) · **待审隔离区**：[candidates/README.md](candidates/README.md)

---

## 快速沉淀：把内容总结加入记忆库

当你刚完成一次有价值的仿真排查、读完一份标准/论文，或者想把本轮对话里的关键结论长期沉淀下来，直接复制下面这段话发给 AI 助手即可（无需手写 YAML 或脚本）：

```text
请帮我把【本轮对话的排查结论 / 指定文档、论文或仿真报告的路径 / 下面粘贴的经验内容】总结提炼并加入 OMP Fluent 记忆库。

请按以下要求处理：
1. 先在现有记忆库中检索是否已有同类卡片，避免重复建卡；若是对已有卡片的补充或修正，请明确列出拟更新的卡片编号与改动对比。
2. 先帮我判断归属层级与分类：
   - 仅适用于单个项目的尺寸、边界命名或个人偏好 → 存入该项目私有记忆层，不写入公共库；
   - 通用 CFD 概念、选型决策树、启发式规则或操作配方 → 归入对应的公共分类（concepts / selectors / heuristics / recipes）；
   - 新发现的 Fluent / PyFluent 报错与避坑经验 → 按踩坑免疫飞轮先蒸馏至隔离区 memory/candidates/，等待我人工复核后再晋级。
3. 严格按 memory/schema/card-frontmatter.schema.json 补齐元数据（id、title、kind、stage、tags、summary 等），提炼可执行的判断标准、公式或反例证据；彻底脱敏，绝不写入本机绝对路径、项目专有名称、许可端点或任何密钥。
4. 完成后运行记忆库与静态校验确认格式合法，把新增或更新的卡片路径、核心摘要及是否需要我人工复核晋级汇报给我。
```

---

## 一、核心概念与核验标准（`concepts/`，18 张）

| 记忆卡片 | 内容简介 |
| --- | --- |
| [按方程和缩放方式选择残差判据](concepts/residual-convergence-criteria.md) | 先核对激活方程、全局或局部缩放、额外归一化和实际阈值，再联合检查守恒与工程量。 |
| [瞬态内迭代和时间统计如何分开判断](concepts/transient-convergence.md) | 区分时间步内求解误差、时间离散误差和统计采样误差。稳态窗口不能跨时间步套用。 |
| [Fluent 连续性残差的定义、缩放与诊断](concepts/continuity-residual-scaling.md) | 压力基求解器对各单元质量失衡取绝对值后求和。全局缩放参考前五次迭代的最大绝对值。区分全局缩放、局部缩放和额外归一化，再核对边界通量与监控量。 |
| [如何联合判断收敛、质量守恒与能量平衡](concepts/convergence-and-conservation.md) | 将所有启用方程的残差、质量与组分收支、能量平衡和目标量稳定性一起审查。统一通量正负号与归一化基准，区分稳态和瞬态。 |
| [无量纲数与物理模型简化条件](concepts/dimensionless-simplification-criteria.md) | 根据特征长度、速度、密度和物性估计 Re、Ma、Ri、Gr、Pr 与 Ra。区分低马赫数与恒密度条件，说明项目采用的浮力筛查阈值。 |
| [烟道截面的偏流角、回流和旋流检查](concepts/duct-flow-distortion-metrics.md) | 区分三维流向角与皮托管零位旋转角。保留轴向速度符号，单列回流和停滞点。按适用测量方法核验截面，速度和浓度 RSD 另查截面均匀性。 |
| [圆形截面等面积布点与探杆插入深度](concepts/equal-area-traverse-method.md) | 测点取等面积环的面积二等分半径。区分距圆心半径、距最近壁面的距离与从同一侧插入的深度。实际点数、测量位置和近壁调整按指定方法核查。 |
| [皮托管与超声波流量计的布置偏差](concepts/flowmeter-layout-error-evaluation.md) | 同截面 CFD 积分作为数值参考。按点位、声路投影和仪表权重计算模拟流量，区分采样偏差、探头响应、时间差算法与现场测量误差。 |
| [三网格收敛指数 GCI 与网格敏感性](concepts/grid-convergence-index.md) | 用相同物理条件下的三套系统加密网格估计表观阶和细网格 GCI。区分百分数与比例，检查渐近范围。振荡、发散或参考值过小时仅报告敏感性。 |
| [网格质量指标、极值和坐标单位](concepts/mesh-quality-standards.md) | 最小体积、最小正交质量、最大偏斜度与最大纵横比用各自的定义和极值。区分原生测量与几何诊断。体积非正时停止，单位未确认时保留 bbox_raw。 |
| [没有现场实测时，仿真结论能支持哪些决策？](concepts/no-field-data-credibility-standard.md) | 按用途检查输入、数值误差、对照证据与结论稳定性。明确缺失的现场数据和适用范围，不能单靠网格收敛、理论关联式或模型间一致性宣称现场验证通过。 |
| [截面平均、回流处理与原始数据保护](concepts/postprocessing-averaging.md) | 区分面积加权、绝对质量流量加权、单向流出平均与带符号净输运。质量分数与摩尔分数使用相应通量。可视化平滑不能改写原始极值和积分。 |
| [截面均匀性与相对标准偏差 RSD](concepts/section-uniformity-rsd.md) | 测点样本、离散总体与面积加权截面使用不同分母。声明采样方式、权重、速度分量和浓度基准。均值接近零时停用 RSD。 |
| [示踪气体稀释法的流量反算与混合检查](concepts/tracer-gas-dilution-method.md) | 守恒式区分注入前与注入后流量。质量分数配质量流率，摩尔分数配摩尔流率或同基准气体体积流率。核查背景、干湿基、实际取样偏差、湍流施密特数及浓度 RSD。 |
| [入口湍流强度估算与流场脉动统计](concepts/turbulence-intensity.md) | 区分充分发展管流的入口经验式、RANS 湍动能对应的速度脉动和单分量时间统计。声明强度按比例或百分数输入，以及参考速度的取法。 |
| [圆管多声道积分的 Gauss-Jacobi 与 OWICS 权重](concepts/ultrasonic-quadrature-weights.md) | 区分 Jacobi 原始权重、弦长系数与速度权重。给出对称平行弦的节点、换算公式和四声道数值对照，核查均匀流响应与实际仪表修正。 |
| [速度剖面的误差、相关性与确认不确定度](concepts/velocity-profile-validation-metrics.md) | 用同位置的模拟值与实测值求 RMSE、MAE、偏差和最大绝对误差。明确 NRMSE 分母，区分 Pearson 相关系数的平方与预测 R²，传播不确定度时考虑相关性。 |
| [壁面 y⁺、首层网格高度与壁面处理](concepts/yplus-wall-treatment.md) | y+ 由首层单元中心到壁面的法向距离和摩擦速度决定。首层全厚约为中心距两倍只适用于近似对称的正交层。按壁面处理选目标，再用实际解检查分布。 |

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
| **配方 (`recipes/`)** | [零许可离线 Case/Data 快速巡检配方](recipes/offline-case-data-inspection.md) | 优先采用零许可离线路由（STEP 审计 -> HDF5 网格检查 -> 场归约与统计），仅在必须实时求解或补算时启动 Fluent。 |
| **预设 (`presets/`)** | [物理工况网格质量预设（MeshProfile）](presets/mesh-profiles.md) | 与 omp_platform.meshing.MESH_PROFILES 严格对应的 4 套标准网格质量门禁预设。 |
| **契约 (`contracts/`)** | [网格质量达到什么标准才能转入求解？](contracts/mesh-to-solve.md) | 转入求解前核对工况、单位、边界和实测极值。最小体积须为有限正数。常规内流稳态 RANS 要求最小正交质量 ≥ 0.10、最大偏斜度 ≤ 0.90。按对应预设复核多面体和纵横比。缺证、超限或网格与回执不符时停在网格阶段。达标后先预览，执行求解仍需授权。 |
| **契约 (`contracts/`)** | [裁决上限与带外授权安全边界契约](contracts/verdict-and-grant-boundary.md) | AI 与机械检查最高仅可推进至 EVIDENCE-COMPLETE；激活 Permission Grant 与签发 Physical PASS 必须经带外 CLI 人工确认。 |

---

## 三、Fluent 24.2 SP0 / PyFluent 踩坑免疫卡（`pitfalls/`，44 张）

全部 44 张经实机验证的避坑卡片已按阶段归类整理，点击下方链接可逐条查阅直达链接与中文避坑说明：

- **几何与网格前处理（12 张）** → [查看完整清单](../docs/memory/pitfalls-catalog.md#mesh)（涵盖非 ASCII STEP 乱码、`BREP_WITH_VOIDS` 耦合壁、Watertight 参数缓存与多流道命名、FTM `FMDFileName`/死区与单位、`AddChildToTask` 静默失败、正交四边形 $\sqrt{2}$ 纵横比、ASCII `.msh` 面朝向与十六进制/十进制区段 ID 等）
- **物理模型、边界条件与多组分（15 张）** → [查看完整清单](../docs/memory/pitfalls-catalog.md#physics)（涵盖压力出口回流组分键名、组分混合密度设置、列表赋值报错、多相/辐射/凝固拼写坑、轴对称自动改名、周期边界 `-shadow` 规范化与多层壳体初始化顺序等）
- **PyFluent API、求解与参数化（11 张）** → [查看完整清单](../docs/memory/pitfalls-catalog.md#api)（涵盖 PyFluent 0.43/0.45 接口变更与 stdout 弃用警告、离散格式属性赋值、监控早停、内部面质量流率正负号、面平均返回 `None`、切求解器句柄失效、参数化工作目录漂移与 SI 单位约定等）
- **后处理、HDF5 场读取、可视化与日志（6 张）** → [查看完整清单](../docs/memory/pitfalls-catalog.md#post)（涵盖 Windows GBK 日志乱码、`vtkFLUENTCFFReader` 读 2D `SV_Y` 错位、HDF5 多分片面场长度、Rake 1000 点上限与矢量图反转/分片缝伪影等）

---

## 四、按仿真阶段选择记忆

[查看自然语言用法](../docs/memory/how-to-use-memory.md) · [对比排气纯流场与组分输运的六阶段召回](../demo/basic-flow-heat-mixing/04-species-transport/README.md)

- **什么时候推荐？** 环境体检、创建计算记录和切换阶段时，系统按 L0–L5 的工作目标和已知工况默认推荐最多 5 条常规摘要。立项、求解、复核另附与收敛有关的摘要。受监控求解出现停滞、振荡或假收敛风险时，还会[按异常自动查卡](../demo/README.md)。AI 根据来源、适用条件与匹配原因选读正文。仅复核已有结果时可直接提问，无需切换阶段。
- **怎样检索？** 默认混合检索会结合中文短语、中英文别名、标签与本地稀疏向量。明确的介质、内外流条件用于过滤已标明冲突的卡。查询模式 `l0`、`l1`、`l2` 分别取目录、摘要、正文，与仿真阶段分开。`pitfalls` 用于查报错。
- **谁的约定生效？** 公共层 `omp-public/*`、个人层 `user/*`、当前项目层 `project/<slug>/*` 依次加载。配置文件旁的 `memory/` 存个人卡。项目卡放在 `projects/<slug>/memory/`。覆盖必须用 `overrides` 指明上游卡片，重复或无效的覆盖会报错。
- **怎样沉淀经验？** 授权交付时根据回滚、回读和监测证据生成项目私有候选。报告会单列推荐、声明采纳或未采纳的理由和候选记录。脱敏候选暂存 `memory/candidates/`，不参与检索或打包。经人工复核后再晋级。推荐不会改变计算设置或批准操作。

# OMP Fluent 渐进式工程记忆库（`memory/`）

[中文首页](../README.zh-CN.md) · [安装指南](../docs/getting-started/README.md) · [使用指南](../docs/usage/README.md) · [通用 Prompt 库](../docs/prompts/README.md) · [Demo 演示](../demo/README.md) · [Skills 技能](../docs/skills/README.md)

本目录是 OMP Fluent 的规范工程知识真源（命名空间 `omp-public/*`），共收录 **57 张经验证的工程记忆卡**（**22 张规范指南卡 + 35 张 Fluent 24.2 SP0 踩坑免疫卡**）。运行时由 `MemoryStore` 按仿真阶段（`L0–L5`）动态按需召回，不提交静态 `index.json`，既省 Token 又避免索引漂移。

- **查看全部 35 张踩坑免疫卡明细**：[Fluent 24.2 SP0 / PyFluent 踩坑免疫卡全索引 →](../docs/memory/pitfalls-catalog.md)
- **学习如何用自然语言查询与扩充记忆**：[记忆库使用与经验沉淀指南 →](../docs/memory/how-to-use-memory.md)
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

## 一、核心概念与核验标准（`concepts/`，13 张）

| 记忆卡片 | 内容简介 |
| --- | --- |
| [Fluent 连续性残差定义、缩放机制与未达标诊断](concepts/continuity-residual-scaling.md) | 解析压力基求解器连续性残差全局缩放逻辑，说明热启动/良好初场下缩放残差偏高的成因，要求结合边界通量与残差云图综合判定。 |
| [多证据收敛与守恒判据](concepts/convergence-and-conservation.md) | 严禁仅凭单一残差判定收敛；必须联合所有启用方程残差、质量/能量守恒、关键工程监控量平稳性与非有限数检查。 |
| [物理模型简化判据与核心无量纲数计算公式](concepts/dimensionless-simplification-criteria.md) | 汇总前置量级核算核心无量纲数（$Re, Ma, Gr, Ri, Pr$）及可压缩性、浮升力/自然对流、层流/湍流等简化判据。 |
| [管道/烟道流场畸变诊断指标与标准阈值](concepts/duct-flow-distortion-metrics.md) | 定义偏流角/旋流角（US EPA $\le 15^\circ$）、速度/浓度相对标准偏差（RSD），区分入口经验湍流度与流场内部局部湍流强度。 |
| [圆形截面等面积布点法原理、半径公式与标准测点数要求](concepts/equal-area-traverse-method.md) | 给出等面积同心圆环精确半径公式 $r_i = R\sqrt{(2i-1)/(2n)}$ 及 ISO 10780、EN 15259、US EPA Method 1/1A 测点与直管段要求。 |
| [皮托管与超声波流量计布置误差计算方法](concepts/flowmeter-layout-error-evaluation.md) | 基于 CFD 真值流量给出点阵皮托管与声路超声波在不同布置下的模拟流量与相对误差 $E_d$ 计算及近壁采样规范。 |
| [网格质量达标标准与诚实单位规则](concepts/mesh-quality-standards.md) | 按物理工况 `MeshProfile` 参数化质量门禁；负体积硬阻断，未确认单位的包围盒一律记为 `bbox_raw` + `coord_unit=unknown`。 |
| [无现场实测条件下 CFD 仿真可信度校核 14 项权威标准](concepts/no-field-data-credibility-standard.md) | 按 ASME V&V 20/40、NASA-STD-7009B 等 14 项国际标准构建无实测可信度证据链，Validation 硬封顶 $\le \text{Level 2}$ 并附局限声明。 |
| [后处理截面平均方式与插值忠实性](concepts/postprocessing-averaging.md) | 定量计算优先采用面积加权或质量流量加权平均而非裸点算术平均；可视化平滑绝不篡改原始数据极值。 |
| [示踪气体稀释法流量标定原理与 CFD 组分模拟规范](concepts/tracer-gas-dilution-method.md) | 基于 ASTM E2029 / ISO 4053 的质量守恒反推公式、理想示踪剂选型准则、Fluent 组分输运与湍流施密特数设置及 RSD 判据。 |
| [多声道超声波流量计积分权重系数推导](concepts/ultrasonic-quadrature-weights.md) | 给出圆形截面多声道超声波流量积分中 Gauss-Jacobi 与 OWICS 数值求积权重系数与声道位置推导及参数表。 |
| [CFD 速度剖面验证与对比指标规范](concepts/velocity-profile-validation-metrics.md) | 以 RMSE、MAE、最大误差及显式分母 NRMSE 为主验收指标；Pearson $r$、$R^2$ 与 CCC 仅作辅助，过零剖面禁用 MAPE。 |
| [壁面 y+ 概念、边界层分区与不同湍流模型精度要求](concepts/yplus-wall-treatment.md) | 定义无量纲壁面距离与首层高度 $h_0 = 2 y_P$，明确 SWF/Scalable/EWT/Low-Re/LES 的 $y^+$ 区间并避开 $5 < y^+ < 30$ 缓冲层。 |

---

## 二、选型决策树、启发式规则、配方、预设与契约（9 张）

| 分类 | 记忆卡片 | 内容简介 |
| --- | --- | --- |
| **选型 (`selectors/`)** | [EN ISO 16911-2 流场预调查分级决策树](selectors/flow-preinvestigation-iso16911.md) | 给出重复性 $R_f$、偏斜度 $S$、波峰因子 $CF$ 公式、95% $t$ 分布表及 Scheme 1–4 测点/声道安装方案决策树。 |
| **选型 (`selectors/`)** | [3 种正交网格方法选型决策树](selectors/meshing-method-selector.md) | 在 `fluent-watertight-polyhexcore`、`gmsh-hxt-bl-poly` 与 `external-mesh-import` 间按几何与许可条件择优选型。 |
| **选型 (`selectors/`)** | [湍流模型选型决策树](selectors/turbulence-model-selector.md) | 根据雷诺数、分离/逆压梯度、传热精度与壁面 $y^+$ 预算选择合适的湍流或层流模型。 |
| **启发式 (`heuristics/`)** | [离散格式、预热顺序与统计约定](heuristics/discretization-warmup-and-stat-conventions.md) | 默认 Hybrid 初始化 + 直接二阶迎风；仅在易发散初段条件触发“一阶短步预热 → 二阶精算”，严禁把一阶结果当终解。 |
| **启发式 (`heuristics/`)** | [发散诊断与单变量恢复矩阵](heuristics/divergence-recovery-matrix.md) | 发散恢复严格遵循“每次只改一个主变量 + 检查点前置 + 硬边界立即停机 + 禁降验收标准”。 |
| **配方 (`recipes/`)** | [Fluent 2024 R2 多负荷参数化设置配方](recipes/fluent-multi-load-parametric.md) | 基于 Fluent 2024 R2 规范的多负荷参数化配方：明确 3 种初始化模式、预建后处理面/报告、开启 Write Data 与并发限制。 |
| **配方 (`recipes/`)** | [零许可离线巡检配方](recipes/offline-case-data-inspection.md) | 优先走零许可离线路由（STEP 审计 → HDF5 网格检查 → 场归约与统计），仅在必须实时求解或补算时启动 Fluent。 |
| **预设 (`presets/`)** | [4 套标准网格质量门禁预设](presets/mesh-profiles.md) | 与 `omp_platform.meshing.MESH_PROFILES` 严格对应的 4 套按物理工况参数化的网格质量门禁预设。 |
| **契约 (`contracts/`)** | [裁决上限与带外授权边界契约](contracts/verdict-and-grant-boundary.md) | AI 与机械检查最高仅推进至 `EVIDENCE-COMPLETE`；激活 `Permission Grant` 与签发 `Physical PASS` 必须经带外人工确认。 |

---

## 三、Fluent 24.2 SP0 / PyFluent 踩坑免疫卡（`pitfalls/`，35 张）

全部 35 张经实机验证的避坑卡片已按阶段归类整理，点击下方链接可逐条查阅直达链接与中文避坑说明：

- **几何与网格前处理（8 张）** → [查看完整清单](../docs/memory/pitfalls-catalog.md#mesh)（涵盖非 ASCII STEP 乱码、`BREP_WITH_VOIDS` 耦合壁、Watertight 参数缓存、`AddChildToTask` 静默失败、ASCII `.msh` 面朝向与十六进制/十进制区段 ID 等）
- **物理模型、边界条件与多组分（13 张）** → [查看完整清单](../docs/memory/pitfalls-catalog.md#physics)（涵盖压力出口回流组分键名、组分混合密度设置、列表赋值报错、多相/辐射/凝固拼写坑、轴对称与多层壳体初始化顺序等）
- **PyFluent API、求解与参数化（8 张）** → [查看完整清单](../docs/memory/pitfalls-catalog.md#api)（涵盖 PyFluent 0.43 字段读取接口变更、离散格式属性赋值、面平均返回 `None`、切求解器句柄失效、参数化工作目录漂移与 SI 单位约定等）
- **后处理、HDF5 场读取、可视化与日志（6 张）** → [查看完整清单](../docs/memory/pitfalls-catalog.md#post)（涵盖 Windows GBK 日志乱码、`vtkFLUENTCFFReader` 读 2D `SV_Y` 错位、HDF5 多分片面场长度、Rake 1000 点上限与矢量图反转/分片缝伪影等）

---

## 四、按仿真阶段选择记忆

[查看自然语言用法](../docs/memory/how-to-use-memory.md) · [对比烟囱纯流场与示踪剂的六阶段结果](../demo/memory-recall.md)

- **什么时候推荐？** 环境体检、创建计算记录和切换阶段时，系统按 L0–L5 的工作目标和已知工况推荐最多 5 条摘要。AI 根据来源、适用条件与匹配原因选读正文。仅复核已有结果时可直接提问，无需切换阶段。
- **怎样检索？** 默认混合检索会结合中文短语、中英文别名、标签与本地稀疏向量。明确的介质、内外流条件用于过滤已标明冲突的卡。查询模式 `l0`、`l1`、`l2` 分别取目录、摘要、正文，与仿真阶段分开。`pitfalls` 用于查报错。
- **谁的约定生效？** 公共层 `omp-public/*`、个人层 `user/*`、当前项目层 `project/<slug>/*` 依次加载。配置文件旁的 `memory/` 存个人卡。项目卡放在 `projects/<slug>/memory/`。覆盖必须用 `overrides` 指明上游卡片，重复或无效的覆盖会报错。
- **怎样沉淀经验？** 授权交付时根据回滚、回读和监测证据生成项目私有候选。报告会单列推荐、声明采纳或未采纳的理由和候选记录。脱敏候选暂存 `memory/candidates/`，不参与检索或打包。经人工复核后再晋级。推荐不会改变计算设置或批准操作。

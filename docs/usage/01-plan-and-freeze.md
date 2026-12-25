# 01 · 立项、方案确认与规格冻结

[← 返回使用指南总览](README.md) · [下一步：批准、求解与监控 →](02-approval-and-solve.md)

仿真最容易浪费时间的地方，不是算得慢，而是“单位搞错、端口认反、出口条件漏填、算完发现没保存需要的截面”。OMP Fluent 要求**先核对、再冻结、后开算**，你只需把资料丢进项目文件夹，然后发给 AI 一段清晰的要求。

---

## 第一步：把你的资料和问题交给 AI（只读核算，先不动手）

把图纸、STEP 几何、已有网格或工况表放到你的项目目录里，然后把下面这段话发给 AI（不确定的项直接写“未知”）：

```text
我想在【可信项目父目录】新建一个名为【英文短项目名】的 CFD 项目，用来回答这个工程问题：
【用一句话说明你想搞清什么，例如：改造后的弯管压降是否超过 90 Pa】。

我手头的资料放在【资料所在路径】，包括：
- 几何/网格：【STEP 文件 / 平面图纸 / 已有米制网格 / 已有 Case&Data】
- 工况与物性：【介质、温度、压力、流量或速度、是否传热或含组分；有表格就直接写文件名】
- 验收指标与资源预算：【核心关注量与允许误差；最多用几小时、多少内存与磁盘】

请先只读检查资料和本机能力，不要创建 Run 或启动 Fluent。结合我的任务原话、介质和流动区域检索工程记忆。已有项目时请限定到该项目，说明哪些建议适用。
1. 核对几何单位、连通性和所有进出口端面；如果有信息缺失或冲突，一次列清只问会影响结论的问题。
2. 把所有工况换算成标准 SI 单位，估算平均速度、Re、Ma、动压和首层网格高度 h0。
3. 给出网格路线、物理模型、离散格式和图件计划。按当前残差缩放方式列出各方程阈值与来源，说明收紧的依据。列出守恒分母、目标量、加权方式、容差、实际观察跨度、连续达标次数和计算预算，等我确认后冻结。
4. 用一张清晰的汇总表展示输入来源、建议假设和预算，等我确认方案后再推进。
```

### 你在这一步需要看什么

- **单位是否对得上**：特别是图纸常用 `mm`、CFD 求解用 `m`，以及标况流量与工况流量的换算。
- **端口是否认准**：每个入口、出口的位置和面积是否与你的图纸一致。
- **是否提前规划了出图**：如果你需要做论文图或特定截面对比，**现在就把目标截面和期刊要求告诉 AI**，避免算完之后发现没保存对应物理量。

---

## 第二步：确认方案后，让 AI 归档原件并冻结规格

当你看完 AI 给出的方案并补充完缺失信息后，直接回复下面这段话：

```text
我确认上面的仿真方案和预算（如有微调：【写出你的修改，没有就删掉这句】）。
请你帮我完成立项与冻结：
1. 把我刚才的原始任务、确认结论和原始几何/工况文件正式归档到项目的只读 inputs/ 目录，并核对文件清单与哈希。
2. 在标题和决策中写清当前工况和目标。生成正式的 v2 仿真规格，建立一个独立的计算记录（Run），并冻结本次计算的规格快照。
3. 核对本次立项返回的记忆建议，用当前 Run 读取必要的正文。完成后告诉我这个 Run 的编号和路径，并告诉我下一步划网格或求解分别需要我批准哪些权限。
目前不要启动 Fluent。
```

### 冻结前检查

准备好 `project.json` 并登记输入后，运行 `omp-fluent check-project <project_dir>`。它只读核对基准规格、输入清单与文件哈希，不创建 Run，不启动 Fluent。成功时 `route` 区分 `legacy`（旧版建档）、`load_only`（仅加载）、`mesh_only`（仅划网）、`solve`（已有输入求解）和 `mesh_then_solve`（先划网再求解）。`live_execution` 仍为 `UNKNOWN`；预检不替代实机能力核验、网格验收、求解预览和授权。

失败时命令以非零状态退出，错误 JSON 写入标准错误。按 `error_code` 和可用的 `issues[].field` 核对规格、输入登记与单位。遇到 `unsupported_route` 时暂停并说明限制，不要通过改单位标签、虚构进出口或改用未受控脚本来求解。正式创建 Run 时会重新校验，不复用上次检查的结论。

### 查版本、入口和守恒基准

`api_discover(path="settings.setup.boundary_conditions.velocity_inlet.*.momentum")` 列出本机 PyFluent v242 生成的字段；`*` 代表一个命名对象模板。加 `query="specification"` 在该子树搜索（最多 50 条）。未安装对应版本时返回 `unavailable`。字段存在不等于当前工况已激活或通过实测；核对实测记录仍用 `capabilities=true`。

- 速度、质量流量入口分别按 `inlet_method: normal-velocity`、`normal-mass-flow-rate` 和 `reference_frame: absolute` 冻结。当前不接受分量、相对速度或质量通量替代。旧式标量补丁不切换入口模式。
- 二维平面 `source.planar_depth` 是物理厚度，`source.reference_depth` 是 Fluent 报告深度（与厚度使用相同的已确认长度格式，默认 1 m）。只有按深度积分的质量流率和热流率乘以厚度与报告深度之比。v2 实算仍限两者均为 1 m，轴对称不适用。
- 稳态无源能量收支可用 `acceptance.energy_balance_abs_tol_w` 限制净不平衡的绝对瓦数，或用 `energy_balance_rel_tol` 限制相对误差。两者同时声明时都要达标。相对分母优先取冻结的正值 `energy_reference_w`，未指定时取各壁面热流率绝对值之和。绝热混合必须指定参考功率或只用绝对误差。缺测不能用零代替。

### 多区域、多材料的物理方案（v3，默认仅核对和冻结）

已有的单流体求解仍用 v2。纯固体导热、多流体回路、流固换热或带体积源的方案可用 `schema_version: 3`。通过 `api_discover(path="simulation_spec.v3")` 读取完整 JSON Schema；`api_discover(path="simulation_spec")` 仍返回 v2。

未声明 `execution` 时，`check-project` 返回 `counts`、`route: spec_only` 和 `live_execution: BLOCKED`。这表示物理声明可以归档，**不表示网格上已找到这些区域，也不表示可以求解或签发验收**。`create_run` 核对登记输入并冻结原声明和 SI 规格。v3 求解事务不接受 STEP 或任意代码补丁；使用受控 `execution` 路线时必须按对应流程预览和授权。

#### 二维参数化网格与受控源项

Fluent 24.2 SP0 已分别验证二维单位深度组合：双固体非共形热接触的四边形网格与 UDF 体热源、同类三角形网格与原生体热源，以及四边形单流体层流对称通道与 UDF 线性阻力。两项 UDF 基准均通过全新会话重开核验。二维实际物理厚度 `planar_depth` 与 Fluent `reference_depth`（默认 1 m）已解耦：报告中的体积、质量流量和热量自动乘以 `integral_scale = planar_depth / reference_depth`，`mass-flow-inlet` 按单位深度写入 `mass_flow / integral_scale`；其它任意厚度物理组合尚未经过独立实机资格登记。仅以 `omp-fluent profile regress` 能回放的组合为本机资格，不外推到三维 UDF、任意源码或其他网格与物理组合。

`omp-fluent mesh-planar --recipe grid.json --project physics.json --prompt task.md --output projects/new-grid` 使用 `[meshing]` 生成新项目，不覆盖旧目录。`physics.json` 是不含 `source` 和 `udf` 的 v3 热物理声明；只支持单位深度（1 m）的平面导热或层流，显式 `regional_setup` 或 `regional_solve`，默认 `mesh_profile: cht-solid-fluid`。下例配方对应一个区域 `body`，左边界 `sink`，其余壁面 `shell`：

```json
{
  "topology":"quad", "max_size_m":0.001, "max_cells":20000, "min_sicn":0.1, "tolerance":0.01,
  "regions":{"body":{"add":[{"box_m":[0,0,0.04,0.01]}], "subtract":[{"box_m":[0.01,0.004,0.02,0.006]}]}},
  "selectors":{"sink":[{"box_m":[0,0,0,0.01]}]}, "remaining_walls":{"body":"shell"},
  "refinements":[{"box_m":[0,0,0.002,0.01],"size_m":0.0005}]
}
```

所有坐标以 m 表示，框为 `[xmin,ymin,xmax,ymax]`。每区先取并集再依次相减，必须连通；可用 `expected_area_m2` 限定面积。`quad` 只接受轴对齐矩形，局部加密沿坐标线延伸以避免悬挂节点。`tri` 还允许 `{"center_m":[0.02,0.005],"radius_m":0.002}`，按完整 CAD 边匹配，不用选择框裁开边。每个选择框必须命中，不能多义。区域间要求非共形热接触及独立壁面对，同一对区域多处接触可用 `interface_selectors` 分组。`inputs/reference/planar-mesh.json` 记录实际面积、边长、单元数和 Gmsh `min_sicn`，不能替代 Fluent 原生质量门禁。

`regional_solve` 配方可加 `"sources":{"energy_regions":["body"],"drag_kg_m3_s":{}}`。列出的热源区使用物理声明中体热源的有符号和，替代而非叠加原生源；线性阻力按流体区域名给出正系数 β，逐分量施加 −βu。已登记网格也可用 `omp-fluent udf-source --project project.json --recipe laws.json --out omp_sources.c`，`laws.json` 为上述 `sources` 对象；用 `register-input <项目> --category udf --file omp_sources.c` 登记，并在新项目冻结前把输出的 `udf` 对象写入 `project.json`。不带参数的 `udf-source` 只探测工具，不代表编译成功。

只允许 `source-v1` 固定模板，源码、编译依赖与哈希必须一致。必须使用 `mesh_profile`，另外独立批准 `udf`（TTY 或令牌），由 Worker 在原生网格门禁后调用内置编译器。重开终解不重新挂载；缺少日志、导出名、host/node 库或挂载证据时不通过。保留 Run 的 `_fluent_cwd` 以便复核。可用 `python demo/run_pyfluent_demos.py --prepare 02-conjugate-heat-transfer` 生成多区域独立预览和授权命令。

#### P1 工程指标、阶段控制、验证与研究入口

- **工程指标与泵曲线（06.1、06.3）**：`regional_solve` 可加 `engineering`，其中 `derived` 表达式只允许 `+ - * /` 和声明过的有量纲 SI 常量/指标（禁用函数调用、索引、属性或任意代码），自动拓扑排序并用量纲向量核对结果单位。派生指标参与联合收敛窗口；`minimum`、`maximum` 和 `pumps`（分段线性 `q`–`dp` 曲线，严格禁止外推）进入守恒门禁。区域积分指标支持 `volume_m3`、`source_power_w`、`temperature_integral_k_m3`，必须与在线与离线重算一致。
- **阶段方程与松弛（06.2）**：区域阶段允许 `equations` 调整、离散格式预热及末段恢复二阶（最终有一阶离散仍拒绝），并在 `SIMPLE` 非纯导热模式下支持单阶段 `relaxation`（`pressure`、`mom`），设置和终解重开均回读核验。
- **闭式循环守恒（07.1）**：无进出口的封闭流体回路声明 `acceptance.closed_section_abs_tol_kg_s` 及至少两个正交截面 `closed_sections`（`name`、`axis`、`origin_m`），离线核验截面的正反向流量、净流量比及外部非穿透面 `SV_FLUX` 总和，绝不以零入口流量作分母。
- **三级网格 GCI 与独立验证（07.2、07.3）**：`omp-fluent validate-study <对比文档.json>`（可加 `--project`、`--sha256`）对三个独立、同物理同指标定义的实机 Run 从回执与哈希核验终解提取指标，按单元数确定粗中细顺序计算 `compute_gci`；迭代散差大于网格差或收敛非单调时返回 `sensitivity_only` 和 `UNKNOWN`。理论与实验对照使用 `{"kind":"validation","checks":[{"run","metric","target","unit","abs_tol","rel_tol","source_type"}]}`，没有现场实验数据时 `credibility_level` 强制封顶为 2。
- **多区域参数研究（09.1、09.2）**：`omp-fluent regional-study prepare <基线项目> --plan study.json` 为每个设计点生成独立兄弟项目和全新冻结 Run（冷启动，不使用跨点热启动，不改基线 `project.json`），参数支持边界温度/速度/热流/压力、体热源功率密度和接触热阻。各分支仍需独立授权后求解。`regional-study evaluate <项目> --runs ...` 从 Run 台账与终解读取证据并列出合格点及按绝对值最小化的非支配候选。
- **科研报告与跨内容一致性（08.1–08.3）**：安装 `[report]` 后，项目 Run 具有有效 `deliver` 授权时使用 `omp-fluent research-report <run> --spec report.json --out reports/<name> --format docx --format pdf`。正文数值通过 `⟦键|格式⟧` 绑定终解回执（未知键或缺格式拒绝），`text_checks`、`tables`、`captions` 中的文本数值必须和同一数据集一致。PDF 嵌入本机中文字体子集并自动检查渲染后非空与数值可提取；`--verify --out <目录>` 只读核对哈希、DOCX OpenXML 和 PDF 文本。产物仍只标 `EVIDENCE-COMPLETE`。

#### 从多实体 STEP 派生三维网格项目

需要当前 Python 环境安装 `[meshing]`。`mesh-regional` 是求解前的外部网格准备入口，不启动 Fluent，不授予权限，不改变源项目的 `inputs/`、物理规格或已有 Run。仅支持每个区域对应一个闭合实体的三维纯导热或层流传热；流体域必须已在 CAD 中建成实体。拒绝实体重叠、未审查内腔、未声明的区域接触、流体贯通面和需要湍流边界层的工况。

1. 在已有项目登记 STEP 和任务文件。把三维 `source` 写入 `project.json`，包含 `kind: step`、已登记的 `rel_path` 和 `sha256`、`dimension: 3`、真实的 `coord_unit`（`m` 或 `mm`）。执行 `omp-fluent mesh-regional <源项目> --inspect`，查看 SI 制的 `bodies`、`faces` 和 `owners`。两个 owner 表示共享接触面。面 ID 只对当前分割结果有效，优先用几何特征。
2. 填写 v3 物理声明和 `execution: regional_setup` 或 `regional_solve`（后者还需监控与求解计划）。所有接触使用 `thermal-contact`、`connection: nonconformal`、两个不同壁面 `zone` 与 `shadow_zone`。不要指定 `zone_id`。区域和面区名称以小写字母开头，只用小写字母、数字、`-` 和 `_`，最多 63 字符，`interior-N` 保留。**该 STEP 项目是预处理输入，不直接冻结执行**。
3. 按物理角色而非面区名称写 JSON 配方。以下例子中流体和固体沿 y 方向相邻、进出口沿 x 方向，坐标需要换成实际检查值：

```json
{
  "volumes": {"flow": {"centroid_m": [0.005, 0.002, 0.004]}, "plate": {"centroid_m": [0.005, 0.006, 0.004]}},
  "selectors": {"feed": [{"normal": [-1, 0, 0]}], "exit": [{"normal": [1, 0, 0]}]},
  "remaining_walls": {"flow": "duct", "plate": "shell"},
  "max_size_m": 0.001, "max_cells": 100000, "min_sicn": 0.1, "tolerance": 0.02,
  "optimize_netgen": true
}
```

体选择器可组合 `centroid_m` 与 `volume_m3`，每个必须唯一匹配。外表面按所属区域匹配 `normal`、`area_m2`、`centroid_m`、`surface` 或字符串 `id`。`remaining_walls` 只吸收该区域未被选择的**外表面**。同一对区域只有一个接触角色时自动收集全部共享面；有多个角色时，必须逐个提供 `interface_selectors`，如 `{"left":[{"centroid_m":[0.0015,0.006,0.004]}],"right":[{"centroid_m":[0.0085,0.006,0.004]}]}`，不使用双侧共有面的法向。不得遗漏或复用面。

4. 执行 `omp-fluent mesh-regional <源项目> --recipe <配方.json> --child <新项目名>`。Gmsh 对分割后的装配体统一划分一次线性四面体网格，接触处复用表面三角剖分，导出时两侧节点和壁面独立编号。`max_cells` 控制总单元数，`min_sicn` 是 Gmsh 有符号逆条件数下限，**不是 Fluent 正交质量**。`tolerance` 用于 CAD 体积及面积相对误差、以面面积平方根归一化的面心偏差，上限 0.05。
   `optimize_netgen` 默认为 `false`，显式开启后在体网格生成后执行一次 Netgen 优化，再核查单元总数、CAD 一致性和质量。四面体另检查 `min_equivolume_ratio`（实际体积与同外接球正四面体体积之比，即 1 减去等体积偏斜度），低于网格档案的正交质量下限时停止并报告最差单元中心。此项筛查不能替代原生正交质量检查。
5. 新项目与原项目同级，登记原 STEP、`inputs/geometry/regional.msh`、原始任务和 `inputs/reference/` 下的意图与网格回执。检查 `check-project <新项目>`，再创建新 Run。`native_quality: pending` 表示还没有 Fluent 实测资格。带外授权并加载后，`mesh_profile: cht-solid-fluid` 要求原生网格检查、最小正交质量和最大等角偏斜度达标才进行配对；未达标应调整配方派生其他新项目，不覆盖原始文件。

#### 受控设置与重载（不迭代）

已有米制 Fluent 网格时，可在新项目中显式声明 `"execution": "regional_setup"`。`source.kind` 必须为 `mesh`，二维仅支持单位厚度和单位参考深度；`resources` 还要给出 `max_wall_seconds` 与 `min_free_disk_gb`。多区按 `zone` 而非物理角色名绑定，求解器材料名称不能重复。使用常物性和显式 `zone` 与 `shadow_zone` 的热接触；`connection` 支持 `conformal` 和 `nonconformal`（非共形要求两侧 100% 几何重叠，部分重叠的非重叠条带热边界策略尚未开放），面热阻 `contact_resistance_m2_k_w` 为非负有限值（非零热阻以 `k = 1 W/(m·K)` 的壁厚材料加 `wall_thickness = R''` 实现，在 A 侧写入并对两侧回读核验）。同区有符号体热源以 W/m³ 相加；不接受动量源、温变表执行路线或非共形 `fluid-continuity`。未提供执行选项时，这些声明仍可按下文规则冻结。

1. `check-project` 应返回 `route: regional_setup` 和 `solve_enabled: false`。`create_run` 冻结后进入 `solve` 层，只预览 `cfd_transaction(dry_run=true, patch={"regional_setup":true}, run_dir=...)`。检查材料、边界、接口两侧和热源。`unverified_operations` 表示尚无通用操作资格，不等于可直接投入生产。
2. 在 `frame` 层单独提案 `solve` 与 `qualify`，由操作者带外批准。用自有空白 solver 会话，连接后回到 `solve` 层重新预览，以该摘要和唯一幂等键提交相同事务，完成后断开。不得用 `solve_control` 初始化、提交任务或用单区补丁替代。
3. `case_inspect(run_dir=..., verify_hashes=true)` 中 `setup_snapshot.phase: regional_setup_only` 表示保存的 Case、设置与区域拓扑回读已核对。配置位于 `setup/physics/<tx_id>/configured.cas.h5`。没有 Data、温度场、热平衡或收敛证据；`final_integrity` 和求解验收仍为 `UNKNOWN`。二维层流双区是已实测组合，其他维度和组合需逐项验证。

同一对区域可用多个独立的 `thermal-contact` 角色描述不同接触面，每个角色分别绑定两侧面区、热阻和监控量，面区不可复用。非共形配对按 CFF 的 `pf0`、`pf1` 全局父面 ID 追溯两侧原始面区，再核对归属、互为 shadow 和覆盖面积；不按自动生成的壁面名称、面积大小或创建顺序猜配。每对原始面区必须唯一对应一对传热壁面。缺失父面、混合来源、重复候选、部分重叠或重载后映射改变均不能验收。同一对固体的两个等面积非共形接口已在三维六面体基准上完成 SP0 实测；不代表新的 STEP 四面体路线已取得同等资格。

面积核验在每份 Case 快照内共享面区索引，按块读取 NCI 面积向量或普通面节点。二维线段按参考深度换算；三维多边形取有向面积矢量的模，不将翘曲面当作三角片面积之和。面积与壁温加权分块累计；完整面场仍通过 CFF 分片合并读取，不能将面积读取的内存上限视为整个审计的上限。

#### 受控迭代、区域热平衡与收敛（`regional_solve`）

在独立项目中声明 `"execution": "regional_solve"`，同时提供 `solution` 和至少一项 `metrics`。`source` 规则与 `regional_setup` 相同。启用能量方程，每个流体区需有独立的入口和压力出口；区域间热接触支持共形和非共形（100% 重叠）配对及 `R'' >= 0`，不支持流体贯通面和非共形部分重叠。纯固体导热（`solver: conduction`）使用 `standard` 初始化，执行器关闭流动与湍流方程（仅保留能量 `temperature` 方程），不设置压力耦合或虚构流量；小功率纯导热算例的默认全局缩放能量残差阈值 `10⁻⁶` 可能放过瓦级热收支偏差，应显式收紧 `solution.residual_criteria.energy`（如实测基准使用 `1e-10`）。

- `solution` 只允许 `standard` 或 `hybrid` 初始化，每阶段都要启用监控；不开放方程冻结、运行内恢复或人工指定 `monitor.observables`（工程量统一来自 `metrics`）。默认全局缩放下能量残差阈值 `10⁻⁶`，流动方程 `10⁻³`。Fluent 原生停止只结束当前请求批次；默认每批至多 10 步、实际观察至少 50 步、连续 3 批联合通过才判收敛。达到冻结阶段预算 `iterations` 仍未达标时记为 `iteration_limit`。
- `metrics` 的字段和加权方式见下方物理声明。`absolute_tol` 使用字段的 SI 单位，`relative_tol` 为比例。共形热接触界面温度默认取 A 侧，可用 `side: b` 指定 B 侧；非共形接口不支持在线 `interface` 温度指标（预检报 `nonconformal_interface_temp_monitor_unsupported`，因 Fluent 原生 surface 报告不支持滑动接口面），在线改监控区域/边界温度和界面 `heat_rate_w`，两侧界面温度由离线审计计算。界面热流率监控以 A 到 B 为正；守恒表则分别以流入各侧为正。
- 每个计算批次同时记录并检查：各流体回路有符号质量流率、各界面的 `region_a` 与 `region_b` 侧热流、每个区域的外边界热流加体积热源、以及全控制体“外边界热流之和加体积热源之和”。热量向内为正，正体热源为产热。绝对热量容差 `energy_balance_abs_tol_w` 按瓦特检查每一项；相对容差 `energy_balance_rel_tol` 要求预先冻结 `energy_reference_w`（W），不能用热源未知或零流量时的零分母自证。两回路反向误差不会互相抵消：区域和界面单独校验。
- 在 `frame` 层提案 `solve` 和 `qualify`，需要自动报告时另含 `deliver`，由操作员带外批准。在 `solve` 层用 `cfd_transaction(dry_run=true, patch={"solve_spec":true})` 预览后用 `solve_control(action="submit")` 排队，由 `python -m omp_fluent_mcp.worker <run_dir>` 执行。Worker 按 `segment_batches`（默认 10 批）分段提交检查点。每个 SP0 `flux-heattransfer` 报告直接采用原生 `(without-sources)` 分量（无源时等于 `Net`），即纯面热流率而不含相邻区域的体热源贡献，再按区域计入各自体积热源功率；不再对每个报告统一减全域总源功率。
- 有体热源时，任一热流报告缺少 `(without-sources)` 就拒绝该次采样，不用 `Net` 替代。只有无源规格允许直接使用 `Net`。
- 离线审计重新检查终解中的两侧归属、互为 shadow 的壁面和面积。均匀面热阻、壁内无发热时，`interface:<role>:jump_error_k` 检查面积加权温差 `T_A − T_B` 与 `−into_a_w × R'' / A` 的绝对差，理想接触的预测温差为零。允许误差取 `max(acceptance.contact_jump_abs_tol_k, acceptance.contact_jump_rel_tol × |预测温差|)`，默认分别为 `1e-6 K` 和 `1e-6`，新规格冻结两项。超限为 `FAIL`，缺配对或场证据为 `UNKNOWN`。旧快照仅在回放时采用缺省值，标记 `jump_limit_source: legacy_default`，不更改原裁决记录。该检查是界面整体一致性检查，不能代替局部热流验证。
- 对内置 6 个官方 PyFluent 基准项目（如 `02-conjugate-heat-transfer`），可在仓库根运行 `python demo/run_pyfluent_demos.py --prepare <case|all>` 新建独立 Run 并提案 `solve` / `qualify`（自定义多区域项目可通过 `omp-fluent` CLI 与 `grant_manage(action="propose")` 完成同等流程）。操作员核对后自行执行返回的带外 `omp-fluent grant approve` 命令（替换批准人并保留 `--require-tty`），随后通过 `solve_control(action="submit")` 与 `python -m omp_fluent_mcp.worker <run_dir>` 排队执行并输出离线审计。该流程不清空旧项目、不代批，也不授予交付权限。
- `flux_audit(run_dir=..., observed_metrics={})` 使用终解重载回执和落盘 Case/Data 独立复核。它会读取多片/分区 `SV_T`，确认每个绑定区域的温度有限、非负且极值与原生报告一致，流体区域具备完整速度压力场；并在解析后的实际传热耦合壁面（非共形配对后 `zoneType=3` 两侧耦合壁面，排除 `zoneType=24` 源接口壳面）上逐面对比 `SV_HEAT_FLUX` 瓦特积分与报告热流，同时按真实面元面积加权 `SV_T` 计算并输出 `interface_temperature_k`（`side_a_k`、`side_b_k`、`jump_a_minus_b_k` 和两侧面积），其中每侧 `SV_T` 即该侧 `c0` 单元区的壁面温度。`build-report` 汇总各区域温度最小/体积平均/最大值、热源功率、区域净值、界面两侧热流及冻结指标。机械裁决不超过 `EVIDENCE-COMPLETE`，且仍需无未决事务、完整重载和各批次回放一致；`Physical PASS` 仍只能由人工带外签发。
- 终解位于 `solve/final/final.cas.h5` 与 `final.dat.h5`。压力、速度场分片必须按全局单元 ID 覆盖所有流体区，不要求覆盖固体；温度场必须覆盖全部单元。不能将缺失的固体速度填为零。

当前已在 Fluent 24.2 SP0 实机验证：`regional_setup` 双区设置重载，以及 `regional_solve` 的（1）二维层流一流体区一固体区、共形理想接触与常物性体热源（V3.6）；（2）二维纯固体导热双固体区、非共形非均匀配对与 `R'' = 0.02 m²·K/W` 接触热阻（52 步收敛，界面热流 48.638132 W 与一维串联热阻解析解相对误差 1.3×10⁻¹³，两侧温差 24.319066 K 与 `Q·R''/A` 一致）；（3）二维层流流固共轭传热、非共形非均匀固体表面配对与 `R'' = 2×10⁻⁴ m²·K/W`、固体体热源 1.6 W（81 步收敛，传入冷却剂热流 1.600000 W，界面温差 0.008000 K 与 `q·R''` 一致）。三维六面体的双固体导热、流固传热、等面积多接口及多热源已通过独立基准；双回路已完成求解与守恒核验，但原纯对流判据未通过，入口导热修正只做了离线对照。非重叠条带边界尚未开放。

沿用 v2 的 `source`、`characteristic_length`、`resources`、`origin`、`confirmed`。二维平面必须给出实际 `source.planar_depth`，三维不填；面积通量、体积源与总功率不能互换。下面是稳态纯导热的物理区块，需和上述项目字段合并，示例数值不是默认值：

```json
{
  "schema_version": 3,
  "physics": {"solver": "conduction", "time_mode": "steady", "energy": true},
  "materials": {"metal": {"kind": "solid", "name": "alloy", "thermal_conductivity_w_m_k": 35}},
  "regions": {
    "body": {"kind": "solid", "zone": "volume-a", "material": "metal"},
    "cover": {"kind": "solid", "zone": "volume-b", "material": "metal"}
  },
  "interfaces": {"joint": {"kind": "thermal-contact", "region_a": "body", "region_b": "cover", "zone": "contact", "contact_resistance_m2_k_w": 0}},
  "boundaries": {"sink": {"kind": "wall", "region": "cover", "zone": "outer", "temperature_k": 300}},
  "sources": {"generation": {"kind": "energy", "region": "body", "power_density_w_m3": 3000}},
  "metrics": {"peak": {"scope": "region", "role": "body", "field": "temperature_k", "reduction": "max", "absolute_tol": 0.2, "relative_tol": 0}},
  "acceptance": {"energy_balance_rel_tol": 0.01}
}
```

- `regions` 按物理角色引用材料，允许多区共用一种材料。`zone` 和可选的界面 `shadow_zone` 是唯一网格绑定；仅重命名绑定不改变 `physical_sha256`。改材料分配、界面、源项、监控定义或二维厚度会改变物理摘要。
- 有流体时选 `pressure-based`，声明 `turbulence`、`operating_pressure_pa` 和 `mass_balance_rel_tol`。流体必须给出密度、动力黏度；开启能量时还需比热、导热系数及至少一种能量容差。固体不填黏度。`fluid-continuity` 仅连接同种流体；`thermal-contact` 不传质，必须给出面热阻，理想接触显式填 0。
- 每个边界指定 `region`。热流动入口和压力出口分别给入口温度、回流温度，出口表压用已确认的 Pa 或 kPa。热壁面只选 `temperature_k`、`heat_flux_w_m2`（0 表示绝热）或 `heat_transfer_coefficient_w_m2_k` 与 `ambient_temperature_k` 组合。对称面不填热条件。
- `energy` 源为有符号的 `power_density_w_m3`，正值加热；`momentum` 源为流体区的 `force_density_n_m3`，分量数等于空间维数。`metrics` 用 `scope` 和 `role` 选择区域、边界或界面。区域可取体积平均，面可取面积平均，流通面可取质量加权平均。热流率、质量流率用面积积分，界面以 `region_a` 向 `region_b` 为正。压差用流动端口 `role` 减 `reference_role`；绝对容差沿用监控字段的 SI 单位，相对容差为比例。

`interfaces.*.connection` 独立描述 `conformal`（默认）或 `nonconformal`。非共形连接必须给两个不同的面区 `zone`、`shadow_zone`。网格配对不改变物理摘要；面热阻大于零时，界面温度监控必须选 `side: a` 或 `b`，分别对应 `region_a`、`region_b`。

v3 的流体动力黏度、流体和固体比热及导热系数可用正数，或形如 `{"model":"piecewise-linear","data":[[280,0.0013],[320,0.0006]]}` 的温变表。首列为严格递增的 K，第二列沿用属性字段的 SI 单位。至少两点，同材料各表须有共同温区，指定壁温及端口温度不可越界。只校验声明，不推断求解温域或允许外推。

### 官方案例的能力边界

下表用于判断相似需求可复用哪些功能。离线基准验证的是对应设置或判据，不是原算例的数值复现。

| 官方参考 | 当前可复用能力 | 不代表已支持 |
|---|---|---|
| [混合弯管](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/mixing_elbow_settings_api.html) | v2 多入口、水力直径湍流入口（`intensity-hydraulic-diameter`）、显式单位缩放（`scale_to_m`）、绝热收支、出口温度 | 未确认单位几何的静默自动猜测 |
| [共轭换热](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/conjugate_heat_transfer.html) | v3 二维/三维共形与非共形（100% 重叠）热接触、非零面热阻、周期性边界配对（`periodic`）、纯固体导热、重载和分区能量核验 | 部分重叠接口非重叠条带热边界、非共形流体贯通面 |
| [CaseSnapshot](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/demo_case_snapshot.html) | 重载后查询已核验的设置与控制量 | 任意 Case 的完整迁移或回写 |
| [MCP 使用示例](https://fluent-mcp.docs.pyansys.com/version/stable/examples/usage_examples.html) | 本机设置树、网格质量及拓扑复核 | 开放代码执行或越权写入 |

### 为什么“冻结规格”能帮你省大麻烦？

- 原始资料归档到 `inputs/` 后只读保护，AI 绝不会意外覆盖你的原图或原始模型。
- 每次计算（`Run`）都有一份带 SHA-256 校验的冻结快照；以后想换工况、加密网格或对比方案，只需让 AI“基于这个基准新建一个 Run”，历史记录永不串味。

---

<details>
<summary>不同手头资料的对应处理方式（AI 会自动按此规则执行）</summary>

| 你手头的资料 | AI 会采用的路径 |
| --- | --- |
| **平面图纸 / 实体装配体** | 先用 FreeCAD 在草稿区提取内部流体域，交付带尺寸三视图和剖视图，等你完成双签核后再晋级为正式输入。 |
| **已确认的流体域 STEP** | 在 Fluent Watertight（多面体-六面体）与 Gmsh 转多面体之间按几何特征选型，检查体积与端口面积。 |
| **已有米制 Fluent 网格** | 直接登记为网格源并做质量与单位体检（未知单位绝不猜测）。 |
| **已保存的 Case/Data** | 配对核验同名 `.cas.h5` 与 `.dat.h5`，按续算（`resume`）模式登记，绝不误做冷启动覆盖。 |

</details>

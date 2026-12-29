# OMP Fluent v5 通用受控仿真架构重构与演进实施计划

- **文档状态**：已定稿（**仅输出计划文档，尚未执行**）
- **定稿日期**：2026-12-29
- **关联基线**：[v4.2 重构蓝图](rebuild-v3-optimal-plan.md) · [通用自动仿真设计提案](general-cfd-automation-plan.md) · [P1 通用性复审](phase1-generality-review.md) · [P11 高级模型资格复查](phase11-model-review.md) · [演示中心](../../demo/README.md)
- **核心目标**：当任意一个陌生 CFD 仿真项目进入平台时，从第一公里（输入自省与规格冻结）到最后一公里（求解、恢复、后处理、科研出图与报告交付）均按统一规范受控执行，彻底消除临时编写野生 `.py` 控制脚本的需求。

---

## 1. 已冻结顶层决策与设计前提

本计划严格遵循以下 5 条已冻结决策，不以短期性价比或历史兼容性妥协架构纯度：

| 决策项 | 已冻结口径 | 架构级硬约束 |
| --- | --- | --- |
| **0. 历史双轨处置** | **彻底废除 `v1/v2/v3` 割裂** | 不保留任何旧版兼容层或过渡共存代码；全部 9 个 PyFluent 官方案例与 2 个盲测算例统一迁移至 `CaseGraph IR v4` 重跑回归 |
| **1. Tier 2 透传** | **开启 `native_settings_ops`** | 经本机实测 `api_tree.v2.json` 实时校验路径/类型/枚举、敏感子树黑名单、`No-Shadowing` 禁绕道守卫、**Tier 2 写入后全量复读 Tier 1 防隐式联动**、以及强制 `cfd-reviewer` 语义复审 |
| **2. Tier 3 UDF** | **仅允许源码 + 本机安检编译** | 零外部预编译 `.dll`/`.so` 黑盒；强制走 `work/udf/ → C AST 安检 → promote-udf → inputs/udf/`，实施**源码 AST + 预处理展开后 AST + 二进制导入表白名单**三重防线 |
| **3. 运行时版本** | **聚焦多机 Fluent 24.2 家族** | 支持多台装有 Fluent 24.2（SP0 / SP01–SP05+、不同路径/核数/OS）的主机；**严禁臆造未经实测的 23.x/25.x 适配**（非 24.2 一律 fail-closed 报错 `unsupported_fluent_version`，仅保留 `VersionQuirkPlugin` 扩展缝） |
| **4. 执行纪律** | **先磨细设计定稿，再分阶段执行** | 本文档作为总计划基准，后续按 Phase A → B → C → D 逐包实施、逐包回归，未经指令不提前改动生产源码 |

---

## 2. 全量问题总账（P1–P12）与红蓝对抗收敛结论

通过对当前代码库的全栈审计与两轮红蓝对抗，共锁定 **12 类系统性通用性障碍**，逐一给出根治路径（零遗漏）：

| 编号 | 问题域 | 当前代码库实证病灶 | 红蓝收敛最优解法 |
| --- | --- | --- | --- |
| **P1** | **v2 / v3 全栈割裂** | [simulation_spec.py](../../src/omp_platform/tx/simulation_spec.py) 与 [regional_spec.py](../../src/omp_platform/tx/regional_spec.py) 导致编译、后端、资格、测量、守恒、研究、续算、出图全面双轨分叉；v3 强迫 `energy=true`（如 [05-catalytic-converter/spec.json](../../demo/basic-flow-heat-mixing/05-catalytic-converter/spec.json) 被迫伪造能量方程与 20 个重复绝热壁面） | 彻底销毁 `v1/v2/v3`，建立唯一 `CaseGraph IR v4`；单区=1 节点多区特例、等温=`thermal.enabled: false`、纯导热=`flow.solver: "none"` |
| **P2** | **Schema 追尾诅咒 vs 安全受控** | 封闭白名单追不上 Fluent 30,000+ 设置项；开放 `run_code` 又毁掉 Saga 事务、真实回读与守恒底线 | 建立**三层受控写通道**：Tier 1 强语义原语 + Tier 2 `api_tree` 自省白名单透传（含 `No-Shadowing` 与复读反篡改）+ Tier 3 沙箱 UDF |
| **P3** | **物理模型覆盖面断层** | 缺多相（VOF/Mixture/Eulerian）、DPM、LES/DES/RSM/转捩、滑移/动网格、非牛顿/真实气体、`outflow`、矢量/剖面入口、等温多区、`MomentumSource` 实机编译 | 拆分为正交可插拔 `PhysicsModules` 插件体系，每模块自带校验、编译、冷重载回读与多态守恒项注册 |
| **P4** | **UDF 与表达式扩展僵硬** | [udf.py](../../src/omp_platform/tx/udf.py) 锁死 `source-v1` 两类常数源项；[expressions.py](../../src/omp_platform/tx/expressions.py) 仅接入 4 个边界字段 | 第一优先级全字段打通 Fluent Named Expressions；第二优先级落地源码级三重防线 C AST 沙箱 UDF |
| **P5** | **陌生项目“第一公里”缺失** | 拿到陌生 CAD/Mesh/Case 时缺自动拓扑/单位/分区自省与 IR 骨架合成，AI 手写巨型严格 JSON 极易碰壁 | 新增 L1 只读 `case_discover`（离线优先生成 `TopologyManifest`）+ L1 写工具 `spec_compose`（增量组装+即时 `precheck`） |
| **P6** | **CAD 建域与建网强拓扑假设** | [meshing.py](../../src/pyfluent_mcp_compat/backends/meshing.py) 写死单流体毫米；[gmsh_volume.py](../../src/omp_platform/meshing/gmsh_volume.py) 限单环平面口且多区禁空腔；复杂 CAD 被迫手写 180 行底层 `workflow_tasks`；2D/3D 建网割裂 | 设计高层语义 `MeshIntent` 编译器（支持自动封口/死区规则/差异化边界层/局部加密 + `native_meshing_ops` 兜底），统一 Fluent Meshing / Gmsh 2D-3D / External Import 与全拓扑 $y^+$/梯度自适应闭环 |
| **P7** | **测量与科研出图“声明式牢笼”** | [measurements.py](../../src/omp_platform/tx/measurements.py) 拒绝已声明字段（`y_plus`/`wall_shear_pa`/`heat_rate_w`/`per_zone`/`reference_role`）；[solve_figures.py](../../src/omp_platform/viz/solve_figures.py) 仅接通 5/16 模板且切面/场量写死 | 合并四套测量为统一 `PostOp DAG` 算子引擎（支持任意场/切面/等值面/采样线/点探针/流线/FFT）+ 声明式 `VizSpec` 排版语法（PyVista + ParaView 双后端全通 4-Pass `figure_audit`） |
| **P8** | **收敛判定与恢复过于原始** | 恢复仅限 v2 SIMPLE/SIMPLEC 的单一 URF；缺伪瞬态/CFL 爬坡、一阶→高阶过渡、分步开启方程；缺多相/反应原子/动网格守恒与周期流 FFT 判据 | 构建受预算约束的多策略 `Recovery Playbook`（L1 温和稳健化 / L2 分步热身 / L3 坏单元与发散坐标定位）+ 多态物理守恒引擎 + 三谱瞬态收敛判据 |
| **P9** | **Study / GCI / 续算碎片化** | `study` (v2) 与 `regional-study` (v3 仅 7 字段冷启动且克隆整套 `project` 目录) 割裂；`continue` 仅限 v2 | 统一为唯一 `StudyDAG`（任意 IR JSON Pointer 补丁 + 零拷贝共享 `inputs/` + 自动热启动/插值兼容性引擎 + 矩阵/GCI/时间步敏感性/DOE/BO） |
| **P10** | **组合资格死锁（`declared_offline`）** | 49 项中 30+ 项仅离线声明；静态穷举模型组合笛卡尔积不可能，遇新组合即卡死 | 建立 **On-Demand Micro-Qualification**：首次遇到未验证组合时，在 7 类拓扑同构微网格上自动跑 10–30 s 探针完成配置/回读/有限求解/冷重载验证并按主机指纹缓存 |
| **P11** | **强绑单机 Windows Fluent 24.2 SP0** | [pyfluent_backend.py](../../src/pyfluent_mcp_compat/backends/pyfluent_backend.py) 写死单机 SP0 假定与编译路径，跨机运行困难 | 以多机 24.2 家族为基准，用 `host_fingerprint` 隔离本机 Profile 与缓存、用 `Fluent242QuirkResolver` 探测 SP 差异替代 Build ID 硬编码，抽象 `ComputeExecutor` 与 `SolverAdapter` 边界 |
| **P12** | **AI 规格过载与安全绕道风险** | 通用 IR 变强后 LLM 一次性写大规格易出错，或借 Tier 2/3 绕过强预检 | `case_discover` + `spec_compose` 增量组装 + 三重编译器守卫（`No-Shadowing` / `Expression-Before-UDF` / 记忆配方召回）+ Tier 2/3 自动触发高风险异质复审 |

---

## 3. 总体架构与不可妥协的 5 条铁律（OMP Universal Architecture v5）

```mermaid
flowchart TD
    subgraph IN["L0-L1 陌生项目第一公里（零盲猜）"]
        RAW["任意原始输入\nSTEP / IGES / FMD / MSH / CAS / 图纸 / Prompt"] --> DISC["case_discover\nOCC / FreeCAD / CFF / 原生只读自省"]
        DISC --> TOPO["TopologyManifest\n实体/空腔/界面/面法向/单位量级/连通图"]
        TOPO --> SYNTH["spec_compose\n按物理模块增量构建 + 缺项澄清"]
    end

    subgraph IR["唯一核心真源：Unified CaseGraph IR v4"]
        SYNTH --> CG["CaseGraph IR v4\nTopology × MeshIntent × PhysicsModules × Laws × Schedule × PostAndViz"]
        CG --> PRE["统一静态校验器\n量纲 / 适定性 / 拓扑闭合 / No-Shadowing 禁绕道"]
    end

    subgraph MUT["三层受控写通道"]
        PRE --> T1["Tier 1: Typed Physics Primitives\n强语义预检 + 强制多态守恒"]
        PRE --> T2["Tier 2: native_settings_ops\napi_tree.v2 白名单 + Post-Tier2 复读 Tier 1"]
        PRE --> T3["Tier 3: Sandboxed Source UDF\n源码 AST + 宏展开 AST + 导入表白名单 + 隔离编译"]
    end

    subgraph EXEC["多机 24.2 受控执行与验证闭环"]
        T1 & T2 & T3 --> QUAL["On-Demand Micro-Qualification\n7 类拓扑同构微网格 10-30 s 实机探针"]
        QUAL --> SAGA["统一 Saga 事务 + Recovery Playbook\nCFL/URF/分步开启/坏网格定位 + 多态守恒审计"]
        SAGA --> ADAPTER["Fluent242Adapter & ComputeExecutor\n多机 24.2 (SP0..SPn) Quirk 自适应 / 本机与扩展执行器"]
    end

    subgraph POST["最后一公里：通用后处理、出图与研究"]
        ADAPTER --> DATA["PostOp DAG 算子引擎\nSlice / Iso / Rake / Probe / Stream / FFT / 任意 SVAR"]
        DATA --> VIZ["Declarative VizSpec 排版语法\n自由面板 + PyVista / ParaView + 4-Pass 硬质检"]
        ADAPTER --> STUDY["Unified StudyDAG\n任意 IR 补丁 / 零拷贝输入 / 兼容热启动 / GCI / DOE / BO"]
    end
```

**5 条绝对不可妥协的架构铁律**：
1. **无静默降级**：Tier 2 `native_settings_ops` 与 Tier 3 沙箱 UDF 在 `run.json` 与报告中永久显式标记 `mutation_tier`，绝不混充 Tier 1 原语；微资格探针通过仅代表 `API-QUALIFIED`，永不等于 `Physical PASS`。
2. **无隐蔽绕道**：严格执行 `No-Shadowing`（Tier 2 不可覆盖 Tier 1 已管辖路径）、`Post-Tier2 Full Tier 1 Readback`（防 Fluent 内部联动篡改）与 `C AST + 预处理 + 导入表` 三重 UDF 沙箱。
3. **无静默数据伪造**：一切新物理模块（多相、反应、动网格、瞬态周期）自带对应的诚实守恒与缺失判据，缺证据一律 `UNKNOWN`，永不填零。
4. **零项目污染**：核心 `src/`、`scripts/`、`skills/`、`memory/` 与出图宏模板保持 100% 几何与算例无关，CI 静态守卫强拦截。
5. **自然外扩飞轮**：高频验证有效的 Tier 2 / Tier 3 通用模式可周期性沉淀升格为 Tier 1 强语义模块，使平台的强校验边界持续外扩。

---

## 4. `CaseGraph IR v4` 字段级详细规范

### 4.1 顶层结构

```python
class CaseGraphSpec(StrictModel):
    schema_version: Literal[4]
    project_slug: SlugStr
    title: str

    source: SourceSpec                                # 不可变输入、维度、单位与重启契约
    materials: dict[Role, MaterialSpec]               # 单相/混合/固体/多相/颗粒正交物性
    topology: TopologySpec                            # 区域/界面/周期/实体组统一图谱
    mesh_intent: MeshIntentSpec | None = None         # 高层声明式建网意图
    physics: PhysicsModulesSpec                       # 正交可插拔物理模块集合

    named_expressions: dict[ExprName, NamedExpressionSpec] = {}
    boundaries: dict[Role, BoundarySpec]              # 显式边界条件
    boundary_defaults: BoundaryDefaultsSpec | None = None
    sources: dict[Role, SourceTermSpec] = {}          # 能量/动量/质量/组分源项
    udf_extensions: list[UdfSourceSpec] = []          # Tier 3: 仅源码 + C AST 安检
    native_settings_ops: list[NativeSettingOp] = []   # Tier 2: api_tree 白名单透传

    execution: ExecutionSpec | None = None            # 多阶段调度、收敛与恢复策略
    reference_values: ReferenceValuesSpec | None = None
    observations: dict[ObsName, ObservationSpec] = {} # 统一 PostOp DAG 观测定义
    acceptance: AcceptanceSpec                        # 多态守恒与物理验收容差
    figures: list[FigureSpec] = []                    # VizSpec 声明式排版或宏调用

    characteristic_length: QuantitySpec
    resources: ResourceBudgetSpec
    confirmed: bool
    origin: str
```

### 4.2 各子区块关键契约

1. **`source`（唯一单位与重启契约）**：
   - `kind`: `cad | mesh | case | case_data`（`case_data` 强制成对 `data_rel_path` + `data_sha256`）。
   - `dimension`: `2 | 3`；2D 统一区分 `two_dim_space: planar | axisymmetric`，`planar` 统一支持任意物理 `planar_depth_m` 与 `reference_depth_m` 按 `integral_scale` 换算（消除旧 v2 `unit depth only` 限制）。
   - `coord_unit`: `m | mm | in`，唯一换算责任方，换算前后强制 Fluent 原生包围盒逐轴校验。
   - `allowed_transitions`: `steady_to_transient | bc_expression_update | mesh_interpolation_restart | model_upgrade`。

2. **`materials`（正交物性联合体 `PropertyLaw`）**：
   - 统一支持：`constant`、`ideal-gas`、`incompressible-ideal-gas`、`real-gas`、`boussinesq`（强检热+重力）、`sutherland`、`piecewise-linear`（严格递增温度节点表且校验边界温度不越界）、`polynomial`、`non-newtonian`（`power-law`/`carreau`/`herschel-bulkley`）、`fluent-database`、`expression`、`udf`（引用经安检的 `DEFINE_PROPERTY`）。

3. **`topology`（单区 = 1 节点多区特例）**：
   - `regions[role]`：`kind (fluid|solid)`、`zone`、`material`、`physics_scope`（可按区裁剪激活方程）、可选 `porous`（阻力向量 + 主轴方向 + 层流区 + 双能量热非平衡）、可选 `motion`（`mrf | sliding | dynamic`）。
   - `interfaces[role]`：`thermal-contact`（含共形/非共形与接触热阻）、`fluid-continuity`、`sliding-mesh`、`overset`；支持 `mesh_interfaces_mode: explicit | prepaired-nci`。
   - `periodic_pairs[role]`：平移/旋转周期配对，原生兼容 Fluent 24.2 读入后 `<primary>-shadow` 规范化命名。
   - `entity_groups[role]`：按模式/列表/区域+类型分组，冻结期展开为排序去重 `resolved_zones`。

4. **`boundaries` 与 `boundary_defaults`**：
   - 支持全量类型：`velocity-inlet`、`mass-flow-inlet`、`pressure-inlet`、`pressure-outlet`、`outflow`、`pressure-far-field`、`wall`、`symmetry`、`axis`、`fan`、`porous-jump`。
   - 入口支持 `normal-scalar`、`vector-components`、`cylindrical-components`；所有边界标量/矢量均支持 `Scalar | Quantity | NamedExpression | SinusoidalLaw | ProfileFile(.prof) | UdfRef(DEFINE_PROFILE)`。
   - **`boundary_defaults` 安全规则（对应压测 S4）**：仅允许匹配原拓扑 `zoneType` 严格一致的 `wall` 或 `symmetry` 面（严禁跨类型吞掉 `inlet`/`outlet`/`interface`），并在冻结快照 `spec-snapshot.json` 中 100% 显式展开为 `expanded_boundaries`。

5. **`physics`（正交可插拔模块，彻底允许等温多区）**：
   - `flow`: `{solver: pressure-based|density-based-implicit|density-based-explicit|none, time_mode: steady|transient, compressible: bool, operating_pressure_pa: float, gravity_m_s2: list[float]|None}`。
   - `turbulence`: `laminar | spalart-allmaras | k-epsilon-realizable | sst-k-omega | rsm | transition-sst | les-smagorinsky | les-wale | les-wmles | des | sbes`。
   - `thermal`: `{enabled: bool, viscous_heating: bool}`（等温多区/多孔/MRF 流体直接设为 `enabled: false`；纯固体导热设为 `flow.solver: "none"` 且 `thermal.enabled: true`）。
   - `radiation`: `off | p1 | do | s2s`。
   - `multiphase`: `off | vof | mixture | eulerian` + `phases[]` + `interactions[]`（表面张力 CSF、曳力/升力、Lee 相变、空化）。
   - `species`: `{enabled, reactions: off|eddy-dissipation|finite-rate-eddy-dissipation|finite-rate|edc, chemkin_ref, surface_reactions}`。
   - `dpm`: `{enabled, coupling: one-way|two-way, injections[]}`。

6. **`mesh_intent`（高层语义建网图，取代手写底层 `workflow_tasks`）**：
   - `backend`: `fluent-watertight | fluent-ftm | gmsh | external-import`。
   - `domain_extraction`: `direct_fluid | extract_internal_void | external_enclosure | multi_region_assembly | fluid_and_solid_with_capping | dirty_cad_wrap`，内置 `capping`、`region_rules`（支持默认死区剔除 + 显式覆写，将 [05-catalytic-converter/mesh_spec.json](../../demo/basic-flow-heat-mixing/05-catalytic-converter/mesh_spec.json) 从 180 行压至 ~25 行）。
   - `sizing`: 全局范围 + 曲率/狭缝 + 任意局部加密对象（`box`/`cylinder`/`sphere`/`boi_body`/`face_labels`/`edge_labels`）。
   - `boundary_layers`: 按壁面角色组差异化配置首层高度、层数、增长率与目标 $y^+$。
   - `native_meshing_ops`: 与 Tier 2 同源的 Meshing `api_tree` 白名单阶段钩子覆写（对应压测 S6）。

7. **`observations`、`acceptance` 与 `figures`**：
   - 废除旧版四套重叠测量概念（`observables`/`metrics`/`engineering`/`measurements`），全部统一为基于 `PostOp DAG` 的 `observations`：任意空间目标（区域/边界/界面/任意斜截面/等值面/裁剪体/采样线/点探针/流线）× 任意场量（含标准场、CFF SVAR 与安全派生表达式）× 任意归约（面/质量/体积平均、积分、通量、极值、分位数、力/力矩系数、分区域 `per_zone`、参照区差分 `reference_target`、时序/FFT/相位平均）。带 `monitor_tol` 的观测自动接入求解监控。
   - `acceptance` 按激活的 `physics` 模块自动装配多态守恒条款（单相/多相相间传质/反应流元素原子守恒/动网格 ALE 储能项）。
   - `figures` 支持声明式 `VizSpec`（`layout` + `panels[]` + `colorbar_groups` + `reference_overlays`）及内置经典宏，PyVista + ParaView 双后端全通并强制过 4-Pass `figure_audit`。

---

## 5. 三大核心安全与运行时协议

### 5.1 Tier 2 `native_settings_ops` 五道安全闸门

1. **本机 `api_tree.v2.json` 实时校验**：必须由本机 Fluent 24.2 `omp-fluent profile generate` 自省生成（记录路径、节点类型、`allowed_values`、只读标志）；离线或缺失 `api_tree` 时 Tier 2 预览报错 `api_tree_required_for_tier2`。
2. **敏感子树绝对黑名单**：封禁 `^file\.`、`^parallel\.`、`^solution\.run_calculation\.`、`^results\.graphics\.picture\.`，以及含 `tui`/`scheme`/`command`/`file_name`/`directory`/`udf` 的任意节点。
3. **`No-Shadowing` 禁绕道守卫**：`TIER1_OWNED_PATH_REGISTRY` 与 Tier 1 编译器共源；Tier 2 试图触碰任何已由 Tier 1 管辖的路径即编译报错 `shadowed_by_tier1_primitive`。
4. **Post-Tier2 全量复读 Tier 1 不变量（压测 S1）**：固定按 `Tier 1 Apply → Tier 2 Apply → Full Tier 1 + Tier 2 Readback` 执行；一旦 Fluent 内部隐式联动篡改了任何 Tier 1 冻结值，Saga 立即回滚并报 `tier2_mutated_tier1_state`。
5. **冷重载复核与高风险审计算账**：冷重载后二次回读验证；台账永久标注 `mutation_tier="tier2_extended"`，强制触发 Micro-Qualification 与独立上下文 `cfd-reviewer` 预审/终审。

### 5.2 Tier 3 源码级 C AST 沙箱 UDF 三重防线

1. **治理流**：草稿写 `projects/<slug>/work/udf/<name>.c` → `omp-fluent udf-check` / MCP `udf_audit` → `omp-fluent promote-udf` 哈希晋级入不可变 `inputs/udf/`（严禁加载外部预编译 `.dll`/`.so`）。
2. **防线 1 — 源码 C AST 安检（`tree-sitter-c`）**：
   - 头文件仅限 `"udf.h"`、`<math.h>`、`<float.h>`，禁路径穿越与任何系统/IO/网络头文件；
   - 禁 `##` 令牌拼接、禁变参宏、禁 `#pragma` / `#include_next`、禁 `extern` 外部函数声明、禁内联汇编 `asm`、禁裸整型转指针与危险库调用；
   - 顶层仅允许 `static` 纯计算辅助函数与白名单 `DEFINE_*` 宏；对 `DEFINE_SOURCE` 强检函数体必须赋值 `dS[eqn]`。
3. **防线 2 — 宏展开后纯 C AST 二次扫描（压测 S2）**：在无网最小 `env` 中执行 `clang-cl /EP`（或 Linux `gcc -E`）预处理展开所有宏，对展开后的纯 C 再次运行完整 AST 审查，彻底封堵宏变形绕过。
4. **防线 3 — 隔离编译 + 二进制导入表白名单（压测 S2）**：
   - 纯 ASCII 无空格短路径（≤ 180 字符）+ `build_minimal_env()` + Windows Job Object / Linux rlimit 隔离编译；
   - 解析产出的 `libudf.dll` PE 导入表（或 Linux ELF `.dynsym`），白名单仅允许 Fluent 运行时核心库与纯数学 CRT 符号，出现任何 OS/IO/进程/网络导入符号即拒载阻断；
   - 源码哈希、展开摘要、编译器工具链哈希、产物二进制哈希与导出符号日志全锚定入 `state.db`，并在微探针中验证加载、Hook 回读与单步有限性。

### 5.3 多机 Fluent 24.2 家族运行时与按需微资格探针

1. **诚实版本范围**：
   - 原生支持多台计算机上的 **Fluent `24.2.0` 全系**（SP0 / SP01–SP05+、Windows / Linux）；非 `24.2.0` 版本 fail-closed 返回 `unsupported_fluent_version`（不伪造未经实测的其他主版本适配，预留 `VersionQuirkPlugin` 扩展缝）。
2. **按主机指纹隔离的本机 Profile**：
   - 取消单机路径与 Build ID 写死；每台 24.2 主机生成独立 `.omp/runtime/profiles/<host_fingerprint>/`（含 `profile-lock.json`、`api_tree.v2.json`、`quirks-detected.json`、`micro-qualify-cache.sqlite`）。
   - `Fluent242QuirkResolver` 根据本机 `api_tree` 与探针回执自动判定 SP0 vs SP05 细微差异；跨 SP 主机续算或比较自动记录 `cross_sp_host_change` 提醒（压测 S5）。
3. **On-Demand Micro-Qualification（按需微资格探针，压测 S3）**：
   - 内置 **7 类拓扑同构微网格模板**（2D 平面、2D 轴对称、3D 单流体、3D 共形双区 CHT、3D 非共形双区 NCI、3D 周期块、3D 滑移双区旋转同心筒），每个 64–200 单元。
   - 遇到本机未缓存的能力组合、Tier 2 操作或 Tier 3 UDF 时，自动选配同构微模板跑 10–30 s 探针：`全量配置 → 真实回读 → 2–5 步有限求解 → 冷重载一致性 → 清理并写入本机缓存`，证明 `API-QUALIFIED` 后放行正式大算例。

---

## 6. MCP 工具面（31 工具）、统一 CLI 与 SQLite v4 契约

### 6.1 MCP 工具面演进（28 → 31 个扁平 100% 纯注解工具）

保持 L0–L5 稳定 `tools/list`（~7k Token）、只读跨层自由、写操作按 `(session_id, run_id)` 门禁，仅新增 3 个高杠杆工具：

| 层级 | 保留工具（28 个） | 新增工具（+3 个） | v5 行为升级要点 |
| --- | --- | --- | --- |
| **L0 `env`** | `env_probe`, `memory_query` | — | `env_probe` 报本机 24.2 指纹、`api_tree.v2` 与微资格缓存状态 |
| **L1 `frame`** | `run_status`, `case_inspect`, `api_discover`, `physics_check`, `create_run`, `set_workflow_phase`, `connect`, `disconnect` | **`case_discover`** `[R]`<br>**`spec_compose`** `[W]` | `case_discover` 输出 `TopologyManifest`；`spec_compose` 增量构建/校验 v4 IR；`api_discover` 支持查 `api_tree.v2` |
| **L2 `mesh`** | `geometry_audit`, `geometry_prepare`, `mesh_audit`, `switch_to_solver` | **`udf_audit`** `[R]` | `udf_audit` 只读执行 C AST 安检；`mesh_audit` 支持 `MeshIntent` 与全拓扑 $y^+$ 反馈 |
| **L3 `solve`** | `cfd_transaction`, `solve_monitor`, `solve_control`, `recovery_diagnose`, `recover_tx` | — | `cfd_transaction` 统一支持 `build_mesh`/`micro_qualify`/`solve_spec`/`refine_mesh`/`recovery_step` |
| **L4 `post`** | `field_extract`, `flux_audit`, `validation_audit` | — | `field_extract` 升级为 `PostOp DAG` 只读执行器；`flux_audit` 升级为多态守恒审计器 |
| **L5 `deliver`** | `figure_render`, `figure_audit`, `report_build`, `approve_gate`, `cleanup_run`, `distill_pitfall` | — | `figure_render` 消费 `VizSpec` 或宏 ID（PyVista + ParaView 双后端） |

### 6.2 CLI (`omp-fluent`) 统一收口
- 新增：`discover`、`compose`、`udf-check`、`promote-udf`、`micro-qualify`、`post`、`render`；
- 合并统一：`study`（合并原 `study` + `regional-study` + `continue`）、`mesh`（合并原 `mesh-build` + `mesh-planar` + `mesh-regional` + `mesh-route` + `mesh-derive`）；
- 删除：`upgrade-spec` 及所有旧双轨命令别名。

### 6.3 SQLite `RunStore` Schema 迁移（v3 → v4）
在 [src/omp_platform/store/_schema.py](../../src/omp_platform/store/_schema.py) 升至 `SCHEMA_USER_VERSION = 4`：
- `run_meta` 新增：`ir_schema_version`、`mutation_tier`（`tier1_only | tier2_extended | tier3_udf`）、`host_fingerprint`；
- 新增表 `micro_qualifications`：记录本机微资格回执绑定与缓存验证状态；
- 新增表 `study_nodes`：记录 `StudyDAG` 零拷贝血缘、`ir_patch_json`/`ir_patch_sha256`、热启动兼容性审计结论。

---

## 7. 第二轮压力测试防漏汇总（S1–S7）

| 编号 | 隐蔽风险点 | 已纳入架构的硬防线 |
| --- | --- | --- |
| **S1** | Tier 2 触发 Fluent 内部联动静默改坏 Tier 1 设置 | 强制 `Tier 1 Apply → Tier 2 Apply → Full Tier 1 + Tier 2 Readback` 双向校验 |
| **S2** | C 宏拼接 / `extern` 声明绕过源码 AST 扫描 | `源码 AST` + `clang-cl /EP 展开后二次 AST` + `libudf.dll 导入表白名单` 三重叠加 |
| **S3** | 微资格微盒与真实算例拓扑失配导致假通过 | 7 类拓扑同构微模板强匹配，缓存键绑定完整拓扑+能力+Tier 2+UDF 指纹 |
| **S4** | `boundary_defaults` 误把漏配入口当绝热壁面 | 严格按原网格 `zoneType` 锁定同类型（仅 `wall`/`symmetry`），冻结快照 100% 显式展开 |
| **S5** | 多机 Fluent 24.2 跨 SP（如 SP0→SP05）续算/对比漂移 | `host_fingerprint` 强记录，跨 SP 续算自动微探针校验，跨 SP 对比显式标 `cross_sp_host_change` |
| **S6** | 极端脏 CAD 超出高层 `MeshIntent` 表达能力 | 提供经 Meshing `api_tree` 校验的 `native_meshing_ops` 阶段钩子覆写 |
| **S7** | AI 用自由 `VizSpec` 画出混量纲/截断色标/过密子图 | 编译期视觉语义门禁（同色标组同量纲全局真值 + 最小子图/字号 ≥ 6 pt）+ 4-Pass `figure_audit` |

---

## 8. 仓库模块“破旧立新”映射清单

| 计划废弃删除的旧双轨模块 | 计划新建的统一 v5 模块 |
| --- | --- |
| `src/omp_platform/tx/simulation_spec.py`<br>`src/omp_platform/tx/single_fluid.py`<br>`src/omp_platform/tx/regional_spec.py`<br>`src/omp_platform/tx/regional_setup.py`<br>`src/omp_platform/tx/spec_upgrade.py` | `src/omp_platform/ir/`<br>(`schema.py`, `topology.py`, `physics_modules.py`, `mesh_intent.py`, `observations.py`, `compiler.py`, `precheck.py`, `tier2_guard.py`) |
| `src/omp_platform/tx/udf.py` | `src/omp_platform/udf/`<br>(`ast_sandbox.py`, `preprocess.py`, `pe_audit.py`, `lifecycle.py`) |
| 散落的几何/网格探测逻辑 | `src/omp_platform/discover/`<br>(`cff_introspect.py`, `cad_introspect.py`, `synthesizer.py`) |
| `src/omp_platform/post/regional_balance.py`<br>`src/omp_platform/post/regional_reference.py` | `src/omp_platform/post/conservation.py`<br>`src/omp_platform/post/postop.py` |
| `src/omp_platform/viz/solve_figures.py`（写死 5 模板） | `src/omp_platform/viz/vizspec.py`<br>`src/omp_platform/viz/macros.py`<br>`src/omp_platform/viz/paraview_exec.py` |
| `src/omp_platform/studies/study.py`<br>`src/omp_platform/studies/regional_study.py` | `src/omp_platform/studies/dag.py`<br>`src/omp_platform/studies/warmstart.py` |
| `src/pyfluent_mcp_compat/backends/steady.py`<br>`src/pyfluent_mcp_compat/backends/regional.py`<br>`src/pyfluent_mcp_compat/operation_qualification.py`<br>`src/pyfluent_mcp_compat/regional_qualification.py` | `src/pyfluent_mcp_compat/fluent242/`<br>(`adapter.py`, `quirks.py`, `api_tree.py`, `tier2_apply.py`, `micro_qualify.py`) |

---

## 9. 四阶段全量实施工作包与验收门禁

### Phase A：统一内核、第一公里自省、Tier 2 安全通道与多机 24.2（A1–A6）

| 工作包 | 核心改造内容 | 验收标准与退出门禁 |
| --- | --- | --- |
| **A1** | 新建 `omp_platform/ir/` 完整 `CaseGraph IR v4` Pydantic v2 Schema、正交物理模块注册表、单一编译器与 `boundary_defaults` 显式展开器 | 离线单测全绿：覆盖 U1–U7 通用迁移测试、等温多区正例、跨类型 `boundary_defaults` 拦截反例、`No-Shadowing` 冲突拦截反例 |
| **A2** | 新建 `omp_platform/discover/`（CFF/HDF5 + STEP/IGES 离线自省输出 `TopologyManifest`）与增量 `spec_compose`；更新 `catalog.py` 至 31 工具并跑 `sync_contracts.py` | `check_tool_surface.py`、`check_skills.py`、`test_mcp_layers.py` 全绿；给定陌生网格/STEP 可零猜测输出完整拓扑骨架与缺项表 |
| **A3** | 升级 `profile generate` 按 `host_fingerprint` 生成 `profile-lock.json` + `api_tree.v2.json` + `quirks-detected.json`；落地 Tier 2 五道闸门（含 Post-Tier2 复读 Tier 1）；升级 `RunStore` 到 `SCHEMA_USER_VERSION = 4` | 离线故障注入测试：模拟 Fluent 联动改坏 Tier 1 值必触发回滚并报 `tier2_mutated_tier1_state`；SQLite v3→v4 迁移测试通过 |
| **A4** | 新建统一 `Fluent242Adapter` 与 `conservation.py` 基础实现，替换 `steady.py`/`regional.py` 双轨；打通单区/多区、等温/热流/导热、稳态/瞬态、共形/非共形/周期性、组分/燃烧、多孔/MRF、全域 Named Expressions 与统一 `observations` | 模拟后端全套回归 + 单机 24.2 实机冒烟通过（含 Tier 2 合法冷门设置写入+回读+冷重载） |
| **A5** | 将 `demo/` 下全部 9 个 PyFluent 官方案例 + 2 个盲测算例迁移至 `CaseGraph IR v4`（含 `05-catalytic-converter` 还原真等温多孔与 `boundary_defaults` 精简重写）并在本机 24.2 实机重跑回归 | 9 官方案例 + 2 盲测全部在新版 `v4` 达成 `EVIDENCE-COMPLETE` 且数值误差符合官方/解析基准 |
| **A6** | 彻底删除旧 `v1/v2/v3` 废弃模块，清理 CLI 与 `AGENTS.md`/Skills 文档，强化 `check_architecture.py` 静态守卫 | `python scripts/verify_release_gates.py --suite A` 全绿；仓库内旧双轨模块零残留 |

### Phase B：通用后处理/科研出图与统一 `StudyDAG`（B1–B4）

| 工作包 | 核心改造内容 | 验收标准与退出门禁 |
| --- | --- | --- |
| **B1** | 落地 `omp_platform/post/postop.py`（`PostOp DAG`）：支持全量 CFF SVAR、安全派生场、任意斜截面/等值面/裁剪体/采样线/点探针/流线/力矩/`per_zone`/`reference_target`/瞬态 FFT 与相位平均；接入 `field_extract` 与在线 Fluent Report 交叉核验 | 离线与在线数值误差对比满足容差；百万单元分块读取内存受控；所有旧版 `measurements.py` 被拒字段全面打通 |
| **B2** | 落地 `omp_platform/viz/vizspec.py` 与 `macros.py`：实现声明式多面板排版语法、语义门禁（S7）与 7+9 类经典宏；深度打通 `paraview_exec.py` 纯数据 JSON 批处理 | 不写一行临时 `.py`，纯用 `VizSpec` 渲染含斜截面、等值面、3D 流线、实验误差棒叠加与跨 Run 差值场的 600 DPI 组图并通过 4-Pass `figure_audit` |
| **B3** | 落地 `omp_platform/studies/dag.py` 与 `warmstart.py`：取代 `study`/`regional-study`/`continue`，支持任意 IR JSON Pointer 补丁、零拷贝 `inputs/` 共享、热启动/插值兼容性自动判定 | 完成单区多参数热启动、多区 CHT 参数扫描、三网格 GCI 与时间步敏感性统一编排，失败点完整保留在总分母 |
| **B4** | CLI 统一收口（`omp-fluent study` / `post` / `render`）与端到端回归测试 | Suite A 全绿 + 典型多工况研究与复杂科研组图实机闭环 |

### Phase C：按需微资格、多策略数值自治与高层 `MeshIntent`（C1–C4）

| 工作包 | 核心改造内容 | 验收标准与退出门禁 |
| --- | --- | --- |
| **C1** | 落地 `pyfluent_mcp_compat/fluent242/micro_qualify.py` 与 7 类拓扑同构微模板库（S3），打通本机缓存 `micro-qualify-cache.sqlite` 与多机 24.2 跨 SP 标记（S5） | 首次遇到新能力组合/Tier 2 自动 10–30 s 完成微探针并缓存；二次调用命中缓存零耗时；故障组合 30 s 内精准止损 |
| **C2** | 升级多策略 `Recovery Playbook`（L1 URF/CFL/伪瞬态/AMG 紧缩、L2 一阶→二阶预热与分步开启方程、L3 发散/最差单元坐标定位）与全谱瞬态收敛判据（时长/平稳/FFT 周期） | 故障注入算例（故意制造初场震荡/发散）能自动按策略恢复或精准定位坏网格坐标停机，且终解严格保持二阶与原容差 |
| **C3** | 落地 `MeshIntent` 统一编译器（Fluent Watertight/FTM + `native_meshing_ops` + Gmsh 2D/3D 统一去单环平面限制 + External Mesh 自动角色映射）与全拓扑 `y+`/梯度自适应 `refine_mesh` 闭环 | 05/06/07/09 与陌生多区/外流/脏几何 STEP 均以简洁 `MeshIntent` 零手工底层任务树完成建网并通过原生质量门禁 |
| **C4** | FreeCAD 参数化建域模板库 + 尺寸自动标注核对升级，打通 `work/geometry/ → promote-geometry → MeshIntent` 全链路 | 2D 图纸/参数几何端到端受控晋级与不可变 `inputs/` 哈希验证通过 |

### Phase D：前沿 Tier 1 物理模块、三重防线沙箱 UDF 与执行器扩展（D1–D4）

| 工作包 | 核心改造内容 | 验收标准与退出门禁 |
| --- | --- | --- |
| **D1** | 新增 Tier 1 高级物理模块：Multiphase（VOF/Mixture/Eulerian + 相间相互作用/相变）、DPM（单/双向耦合 + 注入器）、高级湍流（LES/DES/RSM/转捩）、Motion（Sliding Mesh / 6DOF / Dynamic Mesh）、非牛顿/真实气体、Chemkin 机理与表面反应 | 每模块均具备独立 Schema、兼容规则、冷重载回读断言与对应多态守恒（各相守恒、元素原子守恒、ALE 变形控制体储能） |
| **D2** | 落地 `omp_platform/udf/` 三重防线 C AST 沙箱 UDF 管线（`tree-sitter-c` + 预处理二次 AST + PE/ELF 导入表白名单 + 隔离无网编译 + `promote-udf` + MCP `udf_audit`） | 安全对抗测试 100% 拦截 `system()`、宏拼接 `sys##tem`、`extern` 绕过、越界文件/网络调用与非法导入符号；合法 `DEFINE_PROFILE`/`DEFINE_SOURCE`/`DEFINE_PROPERTY` 实机通过 |
| **D3** | 抽离 `ComputeExecutor` 接口（完善 `LocalWorkstationExecutor`，预留多机 24.2 远端/集群调度执行器接口）与 `SolverAdapter` 清晰边界 | 核心层与执行器/求解器零反向依赖，静态守卫验证通过 |
| **D4** | 全新留出陌生前沿算例盲测验收（涵盖自由液面多相、颗粒追踪、旋转滑移网格、沙箱 UDF 自定义边界/源项、自由 `VizSpec` 论文组图） | **0 临时 `.py` 控制脚本**全链路受控达成 `EVIDENCE-COMPLETE`，全量 Suite A/B 门禁通过 |

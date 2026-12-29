# 从物理问题选冻结路线

## 冻结前要能回答什么

1. 目标量在哪个区域、端面和时段？量纲、符号、参考端、平均或积分方式、允许误差、对照来源是什么？区分已给事实、可推导项和假设。仅合并澄清影响结论或执行边界的缺项，不用默认值伪造确认。
2. 有流动才按真实工况调用 `physics_check(velocity_m_s=u, length_m=L, density_kg_m3=rho, viscosity_pa_s=mu)`。按需给 `area_m2`、实际声速、`target_yplus`、密度差与重力、比热与导热系数。核对 `reynolds`、`mach`、动压、可得的流量、`richardson` 和 `prandtl`。`first_layer_height_m` 是首层高度估计，不是中心距或实测 y⁺。`turbulent_correlation_warning` 时不照搬湍流估式；`compressible_warning` 或显著浮力要求复核状态方程、能量和重力，不能照用恒密度等温方案。
3. 用 `api_discover(path="simulation_spec")` 或 `api_discover(path="simulation_spec.v3")` 查对应声明，`omp-fluent check-project <project_dir>` 对照 `route`、`required_actions`、`convergence_plan` 和摘要。`scope=baseline_freeze` 只评估可冻结性。Planner 给建议；Runner 记录来源、已确认条件和资源约束后冻结。`spec_precheck_blocked` 查 `spec_precheck` 的检查与 `repairs`，核实单位、面积和负荷。改物理需重冻，不改快照，不把修复提示当成任意可提交字段。

## v2 单流体

- 区分 `load_only`、`mesh_only`、`solve`、`mesh_then_solve`。二维平面实算要单位物理和参考深度；轴对称不填平面厚度。压力入口总压、压力出口表压与 `operating_pressure_pa` 分开，核对绝对压。可压缩流用理想气体；远场还要能量、马赫数和方向依据。密度基求解器不填压力速度耦合。
- 端口与实际区名、ID 唯一对应；区分法向速度、总质量流率和面积通量。湍流按模型提供强度及尺度或黏度比；结合近壁处理选择首层。热流动给入口及出口回流温度、显式壁温或热流。混合物按名称给全组分 `mass_fractions`，入口与出口回流分别闭合；校对组分顺序、密度律、扩散和反应假设。非反应混合物按等温和组分守恒约束检查，不能靠省略组分过检。
- 初值为已有解时核对配对来源，按[续算规则](recovery.md)。稳态、瞬态或分阶段切换按[各自时钟与采样](convergence.md)冻结，提前安排工程报告和图件所需场。

## v3 区域、材料和源项

- `spec_only` 可归档但 `live_execution=BLOCKED`。执行源按当前预检接受的米制 Mesh、Case、符合重启条件的 Case/Data 或三维声明式 CAD 选，不把多实体 STEP 直接当已绑定网格。平面给实际 `planar_depth` 和单位 `reference_depth`，区分积分总量与通量密度，勿重复换算。
- 按材料角色分配 `regions`，每区落实边界或接口和唯一网格绑定。温变表按 K 严格递增并覆盖使用温区，禁止外推。每个开式流体连通分量核入口和压力出口；共形 `fluid-continuity` 只连相同流体。闭路给 `closed_sections` 与 `closed_section_abs_tol_kg_s`。纯导热要有温度基准、`standard` 初始化，不设压力耦合或流量。
- `thermal-contact` 不传质，明确两侧 `zone` / `shadow_zone` 和 `contact_resistance_m2_k_w`（理想接触显式为零）。非共形要求完整覆盖，在线用界面 `heat_rate_w`、区域或边界温度，双侧界面温度留给[离线核验](validation.md)。热壁温度、热流密度或对流系数与环境温度组合三选一。体热源为有符号 W/m³。相对热平衡要正的冻结 `energy_reference_w`，绝对限值用 W。
- `regional_setup` 只设置并重载，`solve_enabled=false`。`solve` 层预览独占 `patch={"regional_setup": true}`，按[直接事务](layered-mcp.md)核对 `solve`、`qualify` 后在自有空白会话实施。只认 `case_inspect` 完整复核的 `setup_snapshot.phase=regional_setup_only`，不排队、不初始化，不宣称有 Data、热平衡或收敛。
- `regional_solve` 需要能量、`solution`、显式 `metrics` 和逐阶段监控；按 `scope`、`role`、`reduction`、参考侧和 SI 容差核对，派生量检查量纲，泵曲线不外推。不手填阶段 `observables` 或恢复序列，不禁用必测方程，末段恢复二阶。预览独占 `patch={"solve_spec": true}`，不传面积；按后台路径执行。编译 UDF 只走受控模板、登记源码与依赖哈希、独立 `udf` 强授权及编译挂载回读；普通自动准入不能替代。

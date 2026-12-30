# 从物理问题选冻结路线

## 冻结前要能回答什么

1. 目标量在哪个区域、端面和时段？量纲、符号、参考端、平均或积分方式、允许误差、对照来源是什么？区分已给事实、可推导项和假设。仅合并澄清影响结论或执行边界的缺项，不用默认值伪造确认。
2. 有流动才按真实工况调用 `physics_check(velocity_m_s=u, length_m=L, density_kg_m3=rho, viscosity_pa_s=mu)`。按需给 `area_m2`、实际声速、`target_yplus`、密度差与重力、比热与导热系数。核对 `reynolds`、`mach`、动压、可得的流量、`richardson` 和 `prandtl`。`first_layer_height_m` 是首层高度估计，不是中心距或实测 y⁺。`turbulent_correlation_warning` 时不照搬湍流估式；`compressible_warning` 或显著浮力要求复核状态方程、能量和重力，不能照用恒密度等温方案。

## 冻结规格

用 `api_discover(path="case_graph_spec")` 查看 CaseGraph IR v4 声明。别名 `case_graph_v4` 返回同一结构。公开示例中的全零哈希须换成当前项目登记的文件摘要。

1. 使用整数 `schema_version = 4`。在 `source` 记录相对路径、哈希、维度和已核实的单位。二维平面必须同时给物理厚度与参考厚度。重启使用 `case_data` 并登记两份文件。
2. 在 `topology.regions` 声明区域和材料。在 `topology.interfaces` 和 `topology.periodic_pairs` 关联界面及周期面，逐个核对两侧名称。用 `boundaries` 声明边界角色与条件。使用 `boundary_defaults` 时由实际区域清单展开。
3. 在 `physics` 选择流动、能量、湍流等模块。用 `sources` 声明体源。只读 `udf_audit` 核验源码与摘要，不授予编译或加载权。
4. 用 `execution.stages` 确定迭代数、时间步和残差目标。用 `observations` 指定测量位置、物理量和归约方法，按守恒子句填写 `acceptance`。核对正负号、量纲、参考量和分母。缺测不能视为零。
5. 在 `resources` 明确 `cores`、`memory_gb`、`wall_time_s`。通过 `case_discover`、`spec_compose` 核对缺项与来源，确认后再冻结。修改物理意图或输入须创建新 Run。

`mesh_intent` 描述网格目标。离线编译不代表已生成网格。求解事务使用已绑定的网格、Case 或 Case/Data。用 `load_source` 预览加载，或用 `solve_spec` 预览完整求解。检查事务回读与 `flux_audit`，不要用调用方提供的测量值替代登记证据。

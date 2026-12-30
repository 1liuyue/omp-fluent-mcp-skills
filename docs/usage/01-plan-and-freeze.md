# 01 · 立项与规格冻结

[← 返回使用指南总览](README.md) · [下一步：自主执行与监控 →](02-approval-and-solve.md)

提出仿真任务后，AI 先做零许可核查，资料足够就归档、冻结并继续执行。不必另发“同意方案”“允许启动”或授权命令。

## 给出工程问题和约束

```text
请使用【图纸、STEP、网格或已有 Case/Data 路径】与【工况文件】完成仿真。
关心【工程量、截面、单位和容差】，交付【表格、报告、图件】。
本次计算上限为【核数、内存、时长、磁盘余量】，不可修改【指定的物理条件】。
核对几何单位和端口、工况与物性，估算 Re、Ma 和首层高度。资料完整就直接执行；
若关键输入互相矛盾，请一次列出需要补充的数据。
```

只想比较建模路线时，加一句“只给方案，不建 Run、不启动 Fluent”。只要网格时，明确写“完成网格验收后停止，不求解”。

## AI 如何冻结本次计算

1. 只读检查环境、许可可用性、输入单位、边界角色和适用的工程记忆。区分原始数据与推导量，不能把推测记作已核实的物理条件。
2. 给出网格路线、物理模型、离散格式、各方程残差阈值与来源、守恒分母、监控量及加权方式、容差、窗口跨度、连续达标次数与资源预算。
3. 登记原始任务和源文件，核对只读 `inputs/` 清单与哈希；创建独立 Run，冻结 `spec-snapshot.json`，记录路径、摘要和决策。已冻结的 Run 不就地改写。
4. 根据任务进入网格或求解预览并自动执行。冻结本身不启动 Fluent；资料不完整、超预算或不支持的路线要报告具体缺口。

### 冻结前检查

准备好 `project.json` 并登记输入后，运行 `omp-fluent check-project <project_dir>`。该命令检查规格、清单和输入哈希。检查结果区分 `controls`、`load_only`、`solve` 和 `mesh_only`，冻结成功不保证主机可执行。

失败时命令以非零状态退出，错误 JSON 写入标准错误。按 `error_code` 和可用的 `issues[].field` 核对规格、输入登记与单位。遇到 `unsupported_route` 时暂停并说明限制，不要通过改单位标签、虚构进出口或改用未受控脚本来求解。正式创建 Run 时会重新校验，不复用上次检查的结论。

### 编写 CaseGraph IR v4

用 `api_discover(path="case_graph_spec")` 查看 CaseGraph IR v4 声明。别名 `case_graph_v4` 返回同一结构。公开示例中的全零哈希须换成当前项目登记的文件摘要。

1. 使用整数 `schema_version = 4`。在 `source` 记录相对路径、哈希、维度和已核实的单位。二维平面必须同时给物理厚度与参考厚度。重启使用 `case_data` 并登记两份文件。
2. 在 `topology.regions` 声明区域和材料。在 `topology.interfaces` 和 `topology.periodic_pairs` 关联界面及周期面，逐个核对两侧名称。用 `boundaries` 声明边界角色与条件。使用 `boundary_defaults` 时由实际区域清单展开。
3. 在 `physics` 选择流动、能量、湍流等模块。用 `sources` 声明体源。只读 `udf_audit` 核验源码与摘要，不授予编译或加载权。
4. 用 `execution.stages` 确定迭代数、时间步和残差目标。用 `observations` 指定测量位置、物理量和归约方法，按守恒子句填写 `acceptance`。核对正负号、量纲、参考量和分母。缺测不能视为零。
5. 在 `resources` 明确 `cores`、`memory_gb`、`wall_time_s`。通过 `case_discover`、`spec_compose` 核对缺项与来源，确认后再冻结。修改物理意图或输入须创建新 Run。

`mesh_intent` 描述网格目标。离线编译不代表已生成网格。求解事务使用已绑定的网格、Case 或 Case/Data。用 `load_source` 预览加载，或用 `solve_spec` 预览完整求解。检查事务回读与 `flux_audit`，不要用调用方提供的测量值替代登记证据。

### 官方案例的能力边界

下表用于判断相似需求可复用哪些功能。离线基准验证的是对应设置或判据，不是原算例的数值复现。

| 官方参考 | 当前可复用能力 | 不代表已支持 |
|---|---|---|
| [混合弯管](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/mixing_elbow_settings_api.html) | v4 多入口、水力直径湍流入口（`intensity-hydraulic-diameter`）、显式单位缩放（`scale_to_m`）、绝热收支、出口温度 | 未确认单位几何的静默自动猜测 |
| [共轭换热](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/conjugate_heat_transfer.html) | v4 二维/三维共形与非共形（100% 重叠）热接触、非零面热阻、周期性边界配对（`periodic`）、纯固体导热、重载和分区能量核验 | 部分重叠接口非重叠条带热边界、非共形流体贯通面 |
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

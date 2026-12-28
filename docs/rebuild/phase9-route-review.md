# 第九阶段 · 离线复审 STEP 网格路线

已有的 [`mesh-route`](phase9-sizing.md) 会调用 FreeCAD 检查兼容性。增加 `--review-features` 后，命令只读冻结输入和已提交的网格证据，不探测本机软件，不启动 FreeCAD、Gmsh 或 Fluent，不创建 Run 或授权。

~~~text
omp-fluent mesh-route RUN --review-features FEATURES
omp-fluent mesh-route RUN --review-features FEATURES --evidence-run OTHER_RUN
omp-fluent mesh-route RUN --review-features FEATURES --evidence-run OTHER_RUN --refinements BALLS
~~~

## 准备输入

1. 使用明确指定的 v2 三维单流体 STEP 或 STP Run。需要封盖、提腔或 IGES 缝合的几何先走[草稿和晋级流程](phase9-cad-domains.md)。读取晋级后的流体实体，不能把壳体或草稿的回执用作流体实体回执。
2. `FEATURES` 是 `geometry-features DOMAIN.step --selectors PORTS.json` 返回的完整 JSON。选择器名使用 `角色:从零开始的序号`。例如 `mesh.selectors` 中 `{"feed":[{"normal":[-1,0,0]}]}` 对应 `PORTS.json` 中 `{"feed:0":{"normal":[-1,0,0]}}`。按同一规则列全每个显式角色，保留 `remaining_wall` 的自动分组。面名、数量和对应关系须与冻结配方一致。
3. 在冻结 Run 之前，用 `omp_platform.project.register_input_file(project_dir, file, category="reference")` 登记特征回执和可选的附加局部加密球列表。传入登记后的 `inputs/reference/` 文件路径。命令检查清单摘要、文件路径与摘要、STEP 原文单位和几何回执中的源摘要。既有 Run 未登记这些文件时，不可事后修改其冻结清单。
4. 默认只核对 `RUN`。可用 `--evidence-run` 指定同项目的另一个 Run，命令不搜索其他目录。其有效规格须与待审规格一致，仅允许路线标识不同。传入 `--refinements` 时按附加后的完整配方比较，原网格不能证明加密后仍合格。复审模式与 `--new-run`、`--config-path` 互斥。

## 如何读结果

|字段或状态|含义|
|---|---|
|`routes[method].exclusions`|逐路线列出静态限制。当前 Watertight 适配器要求毫米且不支持局部球，Gmsh 要求非壁面端盖是单环平面。两者分别按实际适配器的面匹配规则检查多解。|
|`routes[method].history`|该路线的历史 L2 证据。复核冻结快照、事务预览摘要、编译参数、原生检查和质量门槛、网格文件、拓扑、几何对应及壁面首层深度。历史 Profile 摘要仅用于追溯。|
|`advisory`|至少有一条兼容路线的历史证据完整。优先保留冻结路线，否则建议另一条通过复审的路线。退出码 0。|
|`confirmation_required`|端口匹配不唯一或与冻结选择器不符。检查 `candidates`。|
|`unknown`|缺少可用证据。例如对应路线尚无已提交网格，或缺少 Gmsh 转换前的读数。|
|`blocked`|输入、事务或产物不一致，几何或网格不满足条件，或两条路线均不兼容。|

后三种状态退出码均为 2，`recommended` 为空。两份 Run 使用同一路线时，优先展示完整证据。没有完整证据时，显式错误优先于缺少证据，调换 Run 的顺序不会掩盖错误。

## 证据范围

只采信事务目录中由 `cfd_transaction` 登记为 `mesh_binding` 的 `selected.json`。核对文件摘要后，对整个记录和事务回读作类型敏感的 JSON 比较。编译请求与配方也按相同规则检查，数字 `1` 不能替代布尔值 `true`。

从 `native-quality.trn` 重读最低正交质量和最大长宽比，按生成时的精度容差与 `ranges.json` 对照。再用全精度范围中的这两项和最大偏斜度核对 `native_quality` 和 `quality.metrics`。其中最小单元体积另与 `quality.cff_diagnostics.min_cell_volume` 对照。台账指标即使高于门槛，若来源数值不符也不能推荐。缺少登记回执、原生数值或 CFF 读数时，历史验证保持 `UNKNOWN`。

历史验证只覆盖相同的几何和控制量。两条路线复核各壁面区相邻单元法向深度中位数，沿用 L2 的首层目标值 0.5 至 2 倍范围。Gmsh 另查转换前棱柱、层偏移、单元数、局部球节点记录和转换前后区域面积与体积。节点存在无法证明加密幅度。最终多面体网格的完整棱柱列覆盖率、当前运行环境、许可和物理结论均保持 `UNKNOWN`。新网格仍需重新预览、授权和验收。

离线回归命令为 `python -m unittest tests.test_mesh_route_review`。测试在临时目录用合成回执构造两条路线的台账，覆盖保留与回退、几何歧义、缺证据、跨项目路径、错误层厚、加密失配和原生记录篡改。本轮未进行实机验证，不增加独立验证样本。

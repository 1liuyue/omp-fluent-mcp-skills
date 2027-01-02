---
name: journal-figure
description: 从 Fluent CAS/DAT、已验证 Run、TRN、XY、CSV 或已有图件制作、重排或只读审查科研图。适用截面云图、矢量、流线、等值面、壁面量、VOF 动画、收敛曲线、实验对照、共享色标组图、投稿版式与清单核验。需要独立复算时配合 fluent-data-offline。普通图片、仅提到图或只核数值时不触发。
---

# journal-figure

## When to use

先辨别只审图、独立出图或受控 Run 交付。以实际图、表、监控记录、场文件或已验证 Run 为依据。审图交只读 Reviewer；快速单图由主会话处理，受控发布由执行方处理。

## When not to use

改物理、补算和写报告用 `fluent-sim-flow`。只复核数值用 `fluent-data-offline`。既要求核查数据又要求独立制图时，先按后者核对原值，再按本规程出图；没有要求审图或制图不因文件名触发。

## Execution workflow

先按[任务分流与执行步骤](references/workflows.md)确定读写范围。只取用户指定的来源。先说明图要回答的物理问题，再选展示方式。按需要读取以下材料。

| 要解决的问题 | 选读 |
| --- | --- |
| 比较热点、共同区域温差、升降温面积、重建偏差与主附图 | [按问题生成分析图](references/analysis.md) |
| 从哪里读、单位与统计能否成立 | [数据证据](references/data.md) |
| 截面、边界、矢量、流管、等值面、间断场和多工况 | [场图与物理坐标](references/field-visualization.md) |
| 残差、监控、误差带、GCI、网格质量与模板输入顺序 | [图表与宏](references/charts.md) |
| 选 PyVista、ParaView 或原生软件，排查 pvpython | [后端选择](references/backends.md) |
| 按文件预检、单图、批量或动画 | [可执行示例](references/examples.md) |
| 栏宽、字体、导出格式、显示插值 | [出版检查](references/publication.md) |
| 缺字段、裁切、失真、哈希、灰度与视觉复核 | [质检与排错](references/quality-control.md) |

- **只审图**：给清单用 `figure_audit(manifest_path=...)`，给图片用 `figure_audit(figure_path=...)`，两者分开。打开实际成品核对，不建 Run、不切层、不渲染。只有截图只能审看得见的内容，不能从颜色反推数值或证明收敛。
- **独立数据**：按[选图与数据核验](references/data.md)核对单位、参考状态、坐标、测面、窗口和权重。日志保留真实步号与中断，表格保留列定义，场文件核对配对、拓扑与覆盖。用新目录离线绘图，记录原始范围、转换和摘要，不写入受控清单。缺同批原始证据不作物理外推。
- **受控交付**按[声明与修订](references/workflows.md)检查快照、终解与当前发布组。每张图有独立 `figure_id`。计划里的 `job` 可用宏或自定义面板。Worker 和 L5 `figure_render` 使用同一批次执行器，按声明重新读终解并登记整组产物。按发布 ID 复核报告和 Gate。交付修订保留旧记录，不改求解快照。
- **跨 Run 比较**使用 Study 中已核实的成员、相同单位和比较工况。通过 `omp-fluent study report <控制Run> --plot` 生成研究报告，复核所有成员依赖。独立出图不能晋级为 Run 或 Study 交付。

| 用户想判断什么 | 优先生成和核对 |
|---|---|
| 两个方案的热点 | 先用同色标原始场、同材共同区温差和面积分布。交代两侧覆盖率、被排除的峰值、均温与 P95 的变化方向。需要测线时独立出补图 |
| 弯道或分流 | 定位图、原始速度模、面内参考矢量与测线，确认流向来自速度分量 |
| 插值对峰值的影响 | 原始单元、同一中心重建、显示采样和测线差商。说明平滑尺度及范围 |
| 压降与换热 | 对应进出口、压力口径、回流和有效功率。缺依据时仅报告可验证的量 |
| 迭代收敛 | 用完整迭代历史。终态残差与收支只支持终态诊断 |

独立出图先执行 `omp-fluent render <job.json> --check`，核对回执再执行 `omp-fluent render <job.json> --out <new-directory>`。预检不会出图。按[示例](references/examples.md)和[组合任务](references/workflows.md)准备数据，附选图理由、缺项与候选图注。指定后端缺失时报告原因和影响范围。

连续场插值只用于展示；不跨孔洞、薄壁、相界或激波。组图共用物理色标，热点、超限、网格、壁面 y⁺ 与统计保留原值，曲线和实验点不美化平滑。见[保真规则](references/publication.md#smoothing)。仅为方法查卡可在同一 Run 用 `memory_query(mode="l1", stage="L5", run_dir=..., query=...)`；卡片不能补造数据。

### 论文图的选图和验收

- 新建分析图先读[问题声明](references/analysis.md)。热点用 `analysis.kind="hotspot_comparison"`，显示重建用 `"reconstruction_effect"`。新路径先读取来源、判定可比范围并计算原始统计，再决定主图与补图。只比较已证明属于同一材料角色的交叠面。缺工况证据只描述记录。
- 旧版 `vizspec` 保留原有 `publication.purpose`、`distribution_regions`、`composition` 和 `allow_split`，显式位置按原要求保留。不要把这些模板配置复制到分析声明。印刷检查以 PDF 回读为准。
- 核对 `*.measurements.json`、图注引用和 `semantic_verified`。按图号验齐所有分张和统计表。原始单元、同点重建、显示采样、测线重心和交段中点分别解释。数值通过情况和物理签核单列。

## Failure handling

权限或来源冲突、未决事务、缺单位或缺字段就停止相应写入。`recipe_ready`、`explore-`、`unplanned_template_or_backend`、`image_rendered=false` 均不证明成图。旧图、配方、清单不匹配时保留旧版、说明失效；先修图，再由有权执行者按要求同步报告。交付失败不重算。

## Completion criteria

受控图核实 `rendered`、`image_rendered=true`、配方、清单、来源哈希与实际文件。检查 `field_display`、文字、颜色、墨迹和印刷质检；像素非空不等于过审。按[目视检查](references/publication.md#review)打开 PNG 和实际交付格式，查灰度、缺字、裁切、遮挡、字体和栏宽。不能目验就明说。按[交付表](references/data.md#handoff)给成品、图注、单位、分辨率、原始依据和局限，不能代签物理结论。

## Example tool calls

仅示例，审查不执行首行。参数分别替换为本次计划和文件。

```mcp-tool-example
figure_render(run_dir="<run_dir>", figure_id="sections-v4")
figure_audit(manifest_path="<manifest_path>")
figure_audit(figure_path="<image_path>")
```

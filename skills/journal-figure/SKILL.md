---
name: journal-figure
description: 制作、重排或只读复审 Fluent 科研图件和配套实验图。用于截面云图、壁面量、收敛曲线、统计对照、投稿版式和清单核验。需先独立复算原始日志或外来场再制图时辅以 fluent-data-offline。不为报告中提到图、普通图片或没有制图要求的数值复核触发。
---

# journal-figure

## When to use

先辨别只审图、独立出图或受控 Run 交付。以实际图、表、监控记录、场文件或已验证 Run 为依据。审图交只读 Reviewer；快速单图由主会话处理，受控发布由执行方处理。

## When not to use

改物理、补算和写报告用 `fluent-sim-flow`。只复核数值用 `fluent-data-offline`。既要求核查数据又要求独立制图时，先按后者核对原值，再按本规程出图；没有要求审图或制图不因文件名触发。

## Execution workflow

- **只审图**：给清单用 `figure_audit(manifest_path=...)`，给图片用 `figure_audit(figure_path=...)`，两者分开。打开实际成品核对，不建 Run、不切层、不渲染。只有截图只能审看得见的内容，不能从颜色反推数值或证明收敛。
- **独立数据**：按[选图与数据核验](references/data.md)核对单位、参考状态、坐标、测面、窗口和权重。日志保留真实步号与中断，表格保留列定义，场文件核对配对、拓扑与覆盖。用新目录离线绘图，记录原始范围、转换和摘要，不写入受控清单。缺同批原始证据不作物理外推。
- **受控补图**：查 `run_status` 与 `case_inspect(run_dir=..., verify_hashes=True)`，先看已有 Worker 成果和冻结的 `figures`，确认无未决事务或急停。只在必要时切 `deliver` 层，按计划使用 `figure_render`。重排用新 `figure_id`；不改冻结规格。省略 `preset` 沿用冻结版式，选择预设见[出版检查](references/publication.md#presets)。

| 来源 | 对应能力与局限 |
|---|---|
| 受控 v4，`auto` 或 `pyvista` | `contour_2d` 以温度或速度模为准；`geometry_locator_sections` 核四个截面、定位与面积平均；`multi_branch_shared_colorbar` 核同 Run 三个截面；`boundary_layer_yplus_panel` 核面数分布。要查实际位置，不以相邻站代替指定站。 |
| 可比研究点 | 明确要求研究报告与图才用 `omp-fluent study report <控制Run> --plot`。核对分母、筛除依据、共同测面与归一化。 |
| v4 | 核实入口是否支持计划的 `convergence_dashboard`。终态残差与收支只支持终态诊断。 |

连续场插值只用于展示；不跨孔洞、薄壁、相界或激波。组图共用物理色标，热点、超限、网格、壁面 y⁺ 与统计保留原值，曲线和实验点不美化平滑。见[保真规则](references/publication.md#smoothing)。仅为方法查卡可在同一 Run 用 `memory_query(mode="l1", stage="L5", run_dir=..., query=...)`；卡片不能补造数据。

## Failure handling

权限或来源冲突、未决事务、缺单位或缺字段就停止相应写入。`recipe_ready`、`explore-`、`unplanned_template_or_backend`、`image_rendered=false` 均不证明成图。旧图、配方、清单不匹配时保留旧版、说明失效；先修图，再由有权执行者按要求同步报告。交付失败不重算。

## Completion criteria

受控图核实 `rendered`、`image_rendered=true`、配方、清单、来源哈希与实际文件。检查 `field_display`、文字、颜色、墨迹和印刷质检；像素非空不等于过审。按[目视检查](references/publication.md#review)打开 PNG 和实际交付格式，查灰度、缺字、裁切、遮挡、字体和栏宽。不能目验就明说。按[交付表](references/data.md#handoff)给成品、图注、单位、分辨率、原始依据和局限，不能代签物理结论。

## Example tool calls

仅示例，审查不执行首行。参数分别替换为本次计划和文件。

```mcp-tool-example
figure_render(run_dir="<run_dir>", figure_id="sections-v4", template="geometry_locator_sections", backend="pyvista", preset="sci-double-col")
figure_audit(manifest_path="<manifest_path>")
figure_audit(figure_path="<image_path>")
```

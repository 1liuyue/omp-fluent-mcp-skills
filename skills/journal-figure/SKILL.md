---
name: journal-figure
description: 制作、重排或复审 Fluent 仿真及配套数据的科学图件，包括几何与网格、截面云图、壁面量、收敛与守恒、瞬态监测、参数研究及实验对照。支持独立投稿图、原始值核对、栏宽与灰度检查、图注和数据溯源。
---

# journal-figure

## When to use

用户提供已求解的 Run、成对场文件、导出的表格、监控记录、实验数据或现成图件。先区分只读审图、离线数据制图和受控 Run 交付。只读审图保留原件，注明能核实到哪一层。

## When not to use

需要改几何、边界或补算时转 `fluent-sim-flow`。只有外来 Case/Data 时先按 `fluent-data-offline` 核实配对、单位和场覆盖。只读复核不启动 Fluent、不创建 Run、不申请写权限。

## Execution workflow

受控交付先看 L5 返回的 `memory.items`。仅重绘或审图时，有对应 Run 就用 `memory_query(mode="l1", stage="L5", run_dir=..., query="平滑与共用色标")` 只读补查。选读时沿用同一范围，核对原始极值、平滑尺度和期刊要求。不要为查卡切层，也不要根据卡片补造场值。交给主流程的取舍记录应带卡片 `id`、正文 `revision` 和实际采用或拒绝的原因，单独审图保持只读。

1. **先确定读者要比较什么。** 从任务、已指定文件和投稿指南找答案。只追问影响科学结论的缺项。按[选图与数据核验](references/data.md)选择所需量、参考状态、时空范围、坐标方向和权重。投稿时每张独立图回答一个问题。紧密相关的分图可共用编号，求解日志和长说明放到图注或复审记录。没有指定刊物时按[出版检查表](references/publication.md)选通用栏宽，不宣称符合某刊。
2. **选实际可用的路径。** 查冻结规格、终解重载回执和哈希。快速看图与投稿用同一套数值。不要从截图取色、生成示意场代替真实结果，或为美观改变均值、极值和原始分辨率。

| 输入 | 能直接交付的内容 |
| --- | --- |
| 已验证的 v2 Run，`figures` 已列出目标模板 | `contour_2d` 优先温度、无温度时速度模。三维 `geometry_locator_sections` 给四个速度截面、定位图和面积平均速度曲线。`multi_branch_shared_colorbar` 在该 Run 内比较三个速度截面。`boundary_layer_yplus_panel` 给壁面 y⁺ 和按面数统计的五段占比。 |
| 有合格计算点的研究 | 控制 Run 需独立 `deliver` 授权。由助手执行 `omp-fluent study report <control-run> --plot`，生成指标图。含均匀度目标且出口共面时还可生成出口组分质量分数对比图。用报告说明被排除点和原因。 |
| 已冻结图件的 v3 区域求解 | 核实所用入口是否可执行 `convergence_dashboard`。终态残差、区域温度和守恒对照只能支持终态诊断。判定过程收敛还需原始历史。 |
| 已授权的表格、监控量或独立研究数据 | 依据列定义和来源离线绘制，使用新的交付目录，保留原始数据和转换记录。不得改写冻结 Run、写入其清单或冒充已授权的 L5 交付。 |
| 只有图片、外来结果、未计划的模板或其他字段 | 场文件先核实配对、拓扑与覆盖。仅有截图时只审可见项。配方可能只返回 `recipe_ready`，模板目录不保证入口可渲染。 |

3. **在授权范围内出图。** 对受控 Run 核对当前层、未决事务与有效 `deliver` 权限。需要授权时只提案，由人独立激活。以 `set_workflow_phase(layer="deliver", ...)` 进入 L5。先看 Worker 是否已出图，重排用新的 `figure_id`，不覆盖旧图。v2 终解使用 `auto` 或 `pyvista`，不走 ParaView。省略 `preset` 沿用冻结版式，显式传入则用该标准预设，见[预设和参数](references/publication.md#presets)。
4. **按物理量选择显示方式。** 遵循[平滑和保真规则](references/publication.md#smoothing)。连续场可在原网格内插值，同组用相同物理尺度，局部放大沿用全图场。严禁模糊截图、填孔或单独调整某组。涉及超限、热点、激波、相界、网格、壁面 y⁺ 和统计量时保留原值。时间曲线与实验点不做美化平滑，重叠时可另画同坐标差值。
5. **核实成品。** 先确认 `status="rendered"`、`image_rendered=true`、像素检查和实际路径。读配方中的 `field_display`、`text_qc`、`color_qc`（适用时）、`field_ink_fraction`、`print_qc` 和清单。用 `figure_audit(manifest_path=...)` 复查文件哈希，用 `figure_audit(figure_path=...)` 检查 PNG。审图时打开实际 PDF 和 PNG，按[四轮目视检查](references/publication.md#review)复核。不得把清单一致或一张非空的 PNG 当作排版已经合格。

## Failure handling

- 拿不到授权、存在 `unknown-interrupted`、哈希不一致、终解缺字段或单位未知，停止相应写入，说明缺什么。不能改冻结规格、扩大授权或自动补算。
- 后端缺失、`unplanned_template_or_backend`、仅有配方或 `image_rendered=false`，如实报告未出图。指定切面与自动位置不符时，不用相近位置顶替。
- 出现缺字、刻度相撞、色标截断、空白面板或 PDF 无可选文字，先修布局和字体再重绘。期刊强制字体缺失时将替代稿标为待确认。无法看图或缺少像素检查依赖时写明未核验项，保留 `UNKNOWN`。
- 只有截图时请求原始场。若网格退化、接触关系不明、平滑掩盖关键结构或物理间断，说明问题并优先提供可验证的原始值对照。缺少原始数据时不补绘。

## Completion criteria

先给独立成品和一句读图结论。附图注、数据来源、实际栏宽、字体、字号、分辨率、色标范围、检查结果及局限。按[交付前核对](references/data.md#handoff)复查每一个实际文件。受控报告在有权限时更新并检查同步状态。机械检查只说明证据完备程度，物理签核留给人。

## Example tool calls

以下仅展示参数组合。实际使用时以已授权的 Run、已计划的模板和工具返回的路径替换示例值。

```mcp-tool-example
figure_render(run_dir="<run_dir>", figure_id="sections-v2", template="geometry_locator_sections", backend="pyvista", preset="sci-double-col")
figure_audit(manifest_path="<manifest_path>")
figure_audit(figure_path="<image_path>")
```

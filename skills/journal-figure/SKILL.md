---
name: journal-figure
description: 从 Fluent 终解和多工况研究制作投稿图、论文图和报告插图。用于平滑云图、消除网格色块、对照原始面值、按栏宽排版、核对字体和色标、撰写图注与只读审图。
---

# journal-figure

## When to use

用户想看温度或速度云图、截面定位与对比、壁面 y⁺、多工况趋势，或要把已有图改成单栏、双栏、可编辑文字的投稿图。先判断是新制图、重排已有终解，还是只审图。

## When not to use

需要改几何、边界或补算时转 `fluent-sim-flow`。只有外来 Case/Data 时先按 `fluent-data-offline` 核实配对、单位和场覆盖。只读复核不启动 Fluent、不创建 Run、不申请写权限。

## Execution workflow

受控交付先看 L5 返回的 `memory.items`。仅重绘或审图时，有对应 Run 就用 `memory_query(mode="l1", stage="L5", run_dir=..., query="平滑与共用色标")` 只读补查。选读时沿用同一范围，核对原始极值、平滑尺度和期刊要求。不要为查卡切层，也不要根据卡片补造场值。交给主流程的取舍记录应带卡片 `id`、正文 `revision` 和实际采用或拒绝的原因，单独审图保持只读。

1. **先确定读者要比较什么。** 从任务、文件、已有报告和投稿指南找答案。只追问会改变数据选择或科学结论的缺项。记录物理量、场位置、单位、切面或端口、坐标方向、权重、工况差异与原始极值。按[出版检查表](references/publication.md)选择版式、字体和输出格式。没有指定刊物时给通用排版稿，标出尚未核实的条款。
2. **选实际可用的路径。** 查冻结规格、终解重载回执和哈希。快速看图与投稿用同一套数值。不要从截图取色、生成示意场代替真实结果，或为美观改变均值、极值和原始分辨率。

| 输入 | 能直接交付的内容 |
| --- | --- |
| 已验证的 v2 Run，`figures` 已列出目标模板 | `contour_2d` 优先温度、无温度时速度模。三维 `geometry_locator_sections` 给四个速度截面、定位图和面积平均速度曲线。`multi_branch_shared_colorbar` 在该 Run 内比较三个速度截面。`boundary_layer_yplus_panel` 给壁面 y⁺ 和按面数统计的五段占比。 |
| 有合格计算点的研究 | 控制 Run 需独立 `deliver` 授权。由助手执行 `omp-fluent study report <control-run> --plot`，生成指标图。含均匀度目标且出口共面时还可生成出口组分质量分数对比图。用报告说明被排除点和原因。 |
| 只有图片、外来结果、未计划的模板或其他字段 | 只审可查证项或提供提取与排版方案。未冻结图件的配方路径可能只生成 `recipe_ready`。目录中声明的模板数不代表全部可直接渲染。 |

3. **在授权范围内出图。** 对受控 Run 核对当前层、未决事务与有效 `deliver` 权限。需要授权时只提案，由人独立激活。以 `set_workflow_phase(layer="deliver", ...)` 进入 L5。先看 Worker 是否已出图，重排用新的 `figure_id`，不覆盖旧图。v2 终解使用 `auto` 或 `pyvista`，不走 ParaView。省略 `preset` 沿用冻结版式，显式传入则用该标准预设，见[预设和参数](references/publication.md#presets)。
4. **让云图平滑，保留可核对的数值。** 连续温度、速度模和出口质量分数默认在原网格内插值。遵循[平滑和保真规则](references/publication.md#smoothing)，同组用相同的物理平滑尺度，局部放大沿用全图场。严禁模糊截图、填孔或单独调整某个工况。对照原始极值和显示范围，图注披露处理方式。涉及超限、热点和突变时用原始场判断。网格、壁面 y⁺、残差、监控点和统计图保留原值。
5. **核实成品。** 先确认 `status="rendered"`、`image_rendered=true`、像素检查和实际路径。读配方中的 `field_display`、`text_qc`、`color_qc`（适用时）、`field_ink_fraction`、`print_qc` 和清单。用 `figure_audit(manifest_path=...)` 复查文件哈希，用 `figure_audit(figure_path=...)` 检查 PNG。审图时打开实际 PDF 和 PNG，按[四轮目视检查](references/publication.md#review)复核。不得把清单一致或一张非空的 PNG 当作排版已经合格。

## Failure handling

- 拿不到授权、存在 `unknown-interrupted`、哈希不一致、终解缺字段或单位未知，停止相应写入，说明缺什么。不能改冻结规格、扩大授权或自动补算。
- 后端缺失、`unplanned_template_or_backend`、仅有配方或 `image_rendered=false`，如实报告未出图。指定切面与自动位置不符时，不用相近位置顶替。
- 出现缺字、刻度相撞、色标截断、空白面板或 PDF 无可选文字，先修布局和字体再重绘。期刊强制字体缺失时将替代稿标为待确认。无法看图或缺少像素检查依赖时写明未核验项，保留 `UNKNOWN`。
- 只有截图时请求原始场。若网格退化、接触关系不明、平滑掩盖关键结构或物理间断，说明问题并优先提供可验证的原始值对照。缺少原始数据时不补绘。

## Completion criteria

先给成品链接和一句读图结论，附图注、数据来源、实际栏宽、嵌入字体和替代、字号、分辨率、色标范围、检查结果及局限。交付报告需重新生成并校验同步状态，保留原始终解和版本。机械检查只说明证据完备程度，物理签核留给人。

## Example tool calls

以下仅展示参数组合。实际使用时以已授权的 Run、已计划的模板和工具返回的路径替换示例值。

```mcp-tool-example
figure_render(run_dir="<run_dir>", figure_id="sections-v2", template="geometry_locator_sections", backend="pyvista", preset="sci-double-col")
figure_audit(manifest_path="<manifest_path>")
figure_audit(figure_path="<image_path>")
```

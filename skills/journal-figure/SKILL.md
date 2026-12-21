---
name: journal-figure
description: 科研级单图与通用组合图制作、PyVista/ParaView 双后端离线渲染、共享色标与 ROI 碰撞审计及图件溯源清单。
---

# journal-figure

## When to use

- 基于已有 Fluent case/data 或提取的截面数据制作学位论文/期刊单图、多工况对比图或几何定位+截面组合图。
- 对已生成图件执行 ROI 非空白、文本框碰撞、共享色标一致性与 4-Pass 视觉审计。

## When not to use

- 尚未完成求解或需要修改求解器边界条件（请使用 `fluent-sim-flow`）。

## Available MCP capabilities

- `figure_render` `[W]`（支持 `backend="auto"|"pyvista"|"paraview"`）
- `figure_audit` `[R]`（校验图件与 `figure_manifest.json` 哈希及视觉质检）
- `memory_query` `[R]`（查询 `omp-public/concepts/postprocessing-averaging`）

## Execution workflow

1. **明确图件契约**：确认单图或 9 类通用组合图模板（如 `geometry_locator_sections`、`multi_branch_shared_colorbar`）、SI 单位、感知均匀色标（如 `viridis`/`cividis`）与出版预设；色标须满足 `colorbar_policy`（等距、统一小数位、零截断、诚实对数标签）。
2. **数据与渲染分离（硬防错）**：所有定量均值（面积加权/质量流量加权）严格基于原始网格数据计算，禁止为视觉平滑篡改极值；Matplotlib `quiver` 配合反转坐标轴时禁用 `angles='uv'`（改用 `angles='xy'` 防箭头反向）；3D/2D 切片须焊缝合并重复顶点，防止分区接缝出现伪黑框。
3. **离线双后端渲染闭环**：切至 `L5 (deliver)` 后调用 `figure_render(run_dir=..., figure_id=..., backend="auto")`，由 `execute_render_worker` 闭环执行 `recipe → render → 像素 QC → 带文件锁原子更新 figure_manifest.json → state.db 产物登记`，自动绑定 `data_sha256`、`recipe_sha256`、`image_sha256`、`pdf_sha256`。
4. **4-Pass 确定性与目视审计**：调用 `figure_audit(...)` 与 `check_colorbar_ticks(...)` 核查 0 字节/损坏图像、ROI 有效覆盖、全白/全黑/单色与 `nearly_blank_image` 异常、文本 bbox 碰撞及共享色标端点覆盖，并人工目视复核。

## Failure handling

- 若所选后端（`pyvista` 或 `pvpython`）不可用，诚实报告 `unavailable` 并给出切换建议，不输出伪造占位图；若缺少 Pillow 无法做单图解码像素质检，`figure_audit` 诚实降级返回 `UNKNOWN (pillow_not_installed_for_pixel_qc)` 而非虚报通过。
- 图件触发 `empty_figure_file`、`unreadable_or_corrupt_image`、`all_white_image`/`nearly_blank_image` 或与 `figure_manifest.json` 哈希不一致时阻断交付，要求重新渲染并导出一致清单。

## Completion criteria

- 图件包含规范 `(a)`/`(b)` 编号、真实比例、SI 单位与完整色标，通过像素 QC 且 `figure_manifest.json` 与磁盘图片 SHA-256 100% 一致。

## Example tool calls

```mcp-tool-example
memory_query(mode="l2", card_id="omp-public/concepts/postprocessing-averaging")
```

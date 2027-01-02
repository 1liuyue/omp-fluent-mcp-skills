# 图表与经典宏

## 曲线和统计

- CSV 选 `x` 列，`field_id` 是纵轴列名。声明 `x_unit`、`unit`，逐列核对。XY 仅接受一组空白分隔的双列数值和常见头行。复杂多曲线先按已核验的列拆分。不要默默丢弃非数值或缺测行。
- TRN 取残差表的真实列名，`unit` 用 `1`。检查步号、重启和断点。预检只覆盖可识别的残差行。跨缺测点要断线，嵌入数据用 `breaks` 记录下一段的起始下标。只有终态值时只能给终态诊断。残差下降本身不能证明守恒或收敛。
- 多条曲线用显式面板的 `sources`，单位保持一致。用 `style.x_label` 和 `style.y_label` 写清量名、单位与基准。颜色、线型、标记至少有两条区分途径，核对实际图例。
- `reference_overlays` 的每组写明 `panel_id`、`label`、`x_unit`、`y_unit`、`x_values`、`y_values`、`style` 和来源 `source_sha256`。支持 line、markers、band 和 errorbar。后两种的 `y_err` 必须是等长非负半宽。外部表的摘要由作者核验，嵌入数组不会证明外部文件来源。
- 实验点保留原始采样和误差定义。在实验位置取模型值，再算“模型减实验”。误差带、时间波动和置信区间要分别说明。GCI 只使用有网格尺度、细化比、可比工况和收敛性依据的计算结果，宏不会自动补齐这些量。

## 宏的输入顺序

单图各接一个 FieldRef。标量用 `contour_2d`，矢量用 `vector_quiver`，流线用 `streamline_3d`，残差用 `residual_monitor`，剖面用 `xy_profile`，网格用 `mesh_slice`，壁面分布用 `yplus_histogram`。直方图默认按样本数计，非面积占比。

| 组图宏 | 依次提供的来源 |
| --- | --- |
| `geometry_locator_sections` | 三维定位、四处截面、面积均值曲线 |
| `multi_branch_shared_colorbar` | 三个同量同单位的截面 |
| `branch_difference_map` | 基准、对比。自动给出对比减基准 |
| `hotspot_inset_closeup` | 一个场，自动按原值最大处放大 |
| `mesh_and_quality_panel` | 全局网格、近壁网格、质量指标样本 |
| `convergence_dashboard` | 真实残差、区域温度时程、守恒统计 |
| `gci_grid_independence` | 随网格尺度变化的指标、相对误差 |
| `validation_vs_experiment` | 数值剖面、测点偏差。另给 profile 面板的 errorbar 叠加层 |
| `boundary_layer_yplus_panel` | 壁面 y⁺、按指定分母计算的五个分段值 |

宏仅编排数据。定位、面积均值序列、测点偏差、五段统计和质量样本均须有原始依据。需要自定义行列或新类型时使用完整 VizSpec。受控入口还要核对每个来源、字段与图层是否有终解证据。

### 分布与误差

面积加权累计分布由原始值及面元面积生成。重复值合并到同一台阶。原始与重建差异只说明展示方法的影响。网格不确定度、实验误差和时间统计分别按已有证据解释。

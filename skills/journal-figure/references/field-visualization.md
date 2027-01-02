# 从原始场到图件

## 数据源和选择器

对同目录、同基名、可独立读取的 `.cas.h5` / `.dat.h5` 指定 `case`，或用 `run` 指向有台账且可核验终解的 Run。两者只选一个。先从来源确认坐标已经是米，再声明 `coord_unit="m"`。这个声明不会缩放坐标。检查 `phase`（默认 `phase-1`）、`available_zones`、`available_fields` 和实际覆盖。

| field_id | 数据与单位 | 附加条件 |
| --- | --- | --- |
| `temperature`、`density` | SV_T，K 或 SV_DENSITY，kg/m^3 | 各区单独确认覆盖 |
| `pressure`、`absolute_pressure` | SV_P，Pa | 前者保留原基准。后者需给经核实的 `pressure_reference_pa` 作加数 |
| `speed` | 向量模，m/s | 分量用 FieldRef 的 `component` 选 x、y、z。箭头用完整向量 |
| `wall_shear`、`yplus` | 壁面剪切应力 Pa，壁面 y⁺ 无量纲 1 | 核对真实壁面字段和量纲。向量剪切量可选分量 |
| `species`、`vof` | SV_Y 的组分列、指定相 SV_VOF，均为 1 | 组分索引写为从 0 起的十进制字符串，先核对组分表。VOF 用原值 |
| `vorticity`、`q_criterion` | SV_VORTICITY，1/s 或 SV_Q_CRITERION，1/s^2 | 只读已有量。缺少导数场时报告缺项 |

## 选取支持域

- 二维选 `zone`。三维切面给 `zone`、`origin_m` 与非零 `normal`。任意站位分设 observation，复核法向、相交面积、区域和实际加权均值。空切面不移站。切过顶点或边时检查零面积退化面。
- 壁面、入口或出口用 `boundary` 代替 `zone`。二维按边长、三维按面积。非平面壁面用 `slice_3d` 显示，不能压成平面。加权均值不等于流量加权或通量积分。
- 矢量和点使用同一局部基。箭头表示面内投影，颜色对应原向量模。用 `style.stride` 等距抽取，`arrow_scale` 指定 Matplotlib 箭头缩放。比较前统一这两项。检查已知方向的矢量与原始分量。
- 画稳态流线时仅给 `seeds_m`、可选 `step_m` 和 `steps`，不指定区域或切面。仅支持第一相的速度模、温度、压力、密度着色。查积分终止原因。流管用 `streamtube_3d` 并给正的 `style.tube_radius_m`，半径仅为显示参数。不得把流线解读为瞬态粒子轨迹。
- 等值面用 `iso_surface_3d`，给三维区、`iso_field` 和其原单位的 `iso_value`。等值面的位置来自单元到节点重建，颜色取相交单元原值。只用于已确认连续、连通的体场。三维 `style.camera` 的两个数依次为仰角和方位角，单位为度。
- 阈值、间断和离散量用 `discontinuous=true` 或 `publication.field_display="cell"`。保留原始单元、孔洞和界面。不跨重合薄壁、断开的区域或材料界面插值。嵌入单元数据须提供 `faces` 和 `association="cell"`，仅在证实拓扑和连续性后声明 `continuous=true`。

## 对照与色标

在显式 VizSpec 中用 `colorbar_groups` 声明组名、单位、`colormap`，面板绑定同一 `colorbar_group`。普通量优先 viridis 或 cividis。跨数量级的正值可用 `scale="log"`。差值标明相减顺序，用 coolwarm 或 RdBu_r 和对称范围。指定 `requested_range` 必须覆盖所有原始值。VOF 推荐固定 0 到 1，超界先查证据。

默认严格同支持域。单元差值要求相同网格、面序与法向。点值使用 `alignment="mapped"` 时只允许目标在真实线段或面的覆盖范围内。不得跨缺测区、孔洞、断层和拓扑差异外推。要跨网格比较时优先在共同物理测点导出经核实的剖面。

## 局部视窗与诊断

- `window_m` 和 `locator_m` 按 xmin、xmax、ymin、ymax 排列，`profile_m` 按 x0、y0、x1、y1 排列。旋转平面坐标由法向确定的正交基投影得到。原始值、单元面积与阈值分母按全部所选区域计算，局部显示范围见 `layers.*.display_grid`。多区域独立插值，共边不串值。
- 以 `cell_profile` 绘制原始剖面。CSV 记录交段、重心、同点线性或滤波重建、交段中点重建、差商与衰减。空域和跨区断线，共边重叠须重新选线。源编号为全局零基下标。缺测保留空值。当标题包含“重建”等限定词时，给 `style.raw_title` 指定原始对照图标题。需要时在 `publication.absolute_limit` 指定原值与同点显示值的绝对偏差限度。
- `contour_2d` 上用 `vectors`、`reference_speed`、`spacing_pt`、`stride` 控制面内箭头。相同色标组统一参考速度和版面间距。用 `threshold` 指定原始单元按大于等于筛选的阈值。核对项目单位及分母。
- 三维组合使用 `renderer_id="scene_3d"`，`style.layers_3d` 中逐一指定各来源的 `renderer_id` 与 `opacity`。支持 `locator_3d`、`slice_3d`、`iso_surface_3d`、`streamline_3d`、`streamtube_3d`。各层共用单位、正交相机和色标，流管还要声明 `tube_radius_m`。原生后端暂不接管这一组合模式。单独的三维表面可交给 PyVista 或 ParaView。

### 空间标记

`profile_m` 的首端为 S1，距离沿 S1 至 S2 计，域外段不接线。圆圈标出全选区原始峰值，另有菱形时对应测线峰值交段中点。R1 等编号按来源区域顺序排，具体区名见图注。端点和标识被遮盖时调整位置或重排。可设物理长度 `scale_bar_m`。线性重建图可用升序 `isolines` 指定等值线，须落在有效重建域内，不能跨材料外推。

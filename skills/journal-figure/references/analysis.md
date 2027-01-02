# 从问题生成分析图

优先用 `analysis` 声明热点对照或显示重建诊断。保留用户指定的物理对象、工况、方向、测线和单位，取消对旧网格槽位和固定英文标注的依赖。手排图、旧宏、单侧场、非平面三维场、通用差值和动画继续使用 `vizspec`。两种声明互斥。分析图的场图和统计图由 Matplotlib 生成，不会把指定的其他后端静默替换为 Matplotlib。

## 如何选问题

- **热点或均匀性**。选 `hotspot_comparison`，声明基准和候选。正温差表示候选更热。先核对材料与坐标，再解释共同域面积、各自域极值、共同域均温差和两侧 P95 之差。自动同时检查均温与高温尾部方向、热点是否被排除、升温是否超过一半共同面积。不得仅挑有利的统计量。
- **重建影响**。选 `reconstruction_effect`，提供原始单元场和测线。原始峰值所在单元的中心重建值、重建场重新搜索的峰值、交段中点曲线和图像采样各有含义。先看偏差条，再读峰位变化和相邻变化方向。显示偏差不能代表数值求解误差。
- **只需单组分布或区域身份不够**。单组可继续用 `distribution_regions`。两组可在 `analysis` 里明确写 `"scopes":["native"]`，只输出各自面积和分布。无冻结区域身份时 `region_role` 取两边实际区域名。不得拿相同名字、相近中心或看似重合的截图证明同材区域。明确要求共同域时，缺项应报告，不能私自改成单侧。

## 离线温度对照

示例的两个路径为任务文件下的已验证 Run。按真实来源替换路径、区域角色和标签。区域角色在两份冻结拓扑中都须唯一且材料定义一致，实际 zone 名可不同。二维使用物理坐标，三维只比较同一物理平面的面积切片，需在来源中给出 `origin_m` 和 `normal`。切片结果不能解释为体积统计。

```json
{
  "sources": {
    "a": {"cut": {"kind":"cff","run":"runs/first","coord_unit":"m","zone":"volume"}},
    "b": {"cut": {"kind":"cff","run":"runs/second","coord_unit":"m","zone":"volume"}}
  },
  "analysis": {
    "kind":"hotspot_comparison",
    "baseline":{"run_id":"a","observation_id":"cut","label":"A"},
    "candidate":{"run_id":"b","observation_id":"cut","label":"B"},
    "region_role":"body",
    "field_id":"temperature",
    "difference":"candidate_minus_baseline",
    "scopes":["native","common"],
    "products":["main","distribution","direction"]
  },
  "publication":{"journal":"jfm","preset":"sci-double-col"}
}
```

在给定工作的只读输入之外准备任务文件，使用 `omp-fluent render <job.json> --check`，检查来源、有效单元数、区域、面积、时间、重建可用性和产品清单。核对后用 `omp-fluent render <job.json> --out <new-directory>` 生成独立图包。预检没有成图，资源估计只含数值列的字节下界。离线结果不得登记为受控发布。

没有测线时主图仍可独立回答热点问题。确需测线时把 `transect` 加入 `products`，并提供 `profile_m` 的 S1、S2 顺序坐标。可用 `window_m` 指定覆盖整条线段的局部窗，顺序为 xmin、xmax、ymin、ymax。使用 `zones` 同读所需区域，温度主图保留各自全场，区域峰值和统计限定到 `region_role`。`range` 可指定不裁剪原始场的色标端点，温度对照统一换成 °C，差值为 K。

有同条件要求时用 `fixed_conditions` 列出需逐项一致的冻结路径，如 `physics.flow.time_mode`。用 `design_variables` 列出本研究允许改变的路径。缺项和已知冲突会阻断相应任务。只匹配几项摘要不能证明全部工况可比。时间缺失时只描述两组记录。需要容差面积或超限面积时给 `tolerance_k` 或 `limit_degC` 以及依据 `threshold_source`。正负分类仍使用未舍入值，另报容差内比例。

灰度下难以判断连续温差的正负时，声明 `direction` 产品。它按原始交片数值的符号区分升温、降温和相等，白色表示共同域以外。`window_m` 可单独指定第二个局部视图。符号只代表数据差异方向，不证明显著性。

在 `publication` 中设置栏宽、期刊与 `max_height_mm`。允许分张时设 `allow_split=true`，预检返回 `product_pages`。实际拆分保留原比例、字号和跨页分图字母，查 `print_qc.continuation` 与 `*.part-2.pdf`。一个图号共用图注。若完整行也无法排下，报告 `VIZ_NO_FEASIBLE_LAYOUT`。单栏和双栏都须检查成品。

## 单 Run 方法图

将下列对象放入冻结的 `figures`，或通过现有 L5 修订入口提交完整新版声明。示例使用单位方格坐标，生产任务须按预检替换。独立预检时取内部 `job`，将来源改为实际已验证 Run 或明确的 CAS 路径。速度参考箭头仅在存在可投影速度分量时使用。

```json
{
  "figure_id":"line-bias",
  "job":{
    "sources":{"self":{"cut":{"kind":"cff","run":".","coord_unit":"m","zone":"volume"}}},
    "analysis":{
      "kind":"reconstruction_effect",
      "field_id":"speed",
      "source":{"run_id":"self","observation_id":"cut","label":"Flow"},
      "profile_m":[0.0,0.5,1.0,0.5],
      "window_m":[0.0,1.0,0.0,1.0]
    },
    "publication":{"journal":"nature","preset":"sci-double-col"}
  }
}
```

分区交界和无效区间必须断开。并列峰或缺中心重建时不报告唯一峰位移动。剖面横轴从 S1 起算，包含未进入所选域的起始区。参考速度可额外在 `analysis` 设置 `reference_speed`，单位 m/s。

## 跨 Run 的受控 Study

下列对象放入 Study 的 `figures`，a 和 b 为冻结研究点名。按实际成员修改。通过 `omp-fluent study report <control-run> --plot` 更新研究发布组。受控任务不允许嵌入原始数组、文件路径、外部覆盖曲线或现成图像。所有成员均需通过原有资格及来源校验。多方案比较逐对声明，显式指定共同基准。

```json
{
  "figure_id":"matched-temperature",
  "job":{
    "sources":{
      "a":{"cut":{"kind":"cff","run":".","coord_unit":"m","zone":"volume"}},
      "b":{"cut":{"kind":"cff","run":".","coord_unit":"m","zone":"volume"}}
    },
    "analysis":{
      "kind":"hotspot_comparison","region_role":"body",
      "baseline":{"run_id":"a","observation_id":"cut","label":"A"},
      "candidate":{"run_id":"b","observation_id":"cut","label":"B"},
      "products":["main","distribution"]
    },
    "publication":{"journal":"jfm","preset":"sci-double-col"}
  }
}
```

## 阅读证据与复核

预检与实际渲染的 `analysis_resources` 单列分析阶段耗时、截至该阶段的进程驻留内存峰值和进入几何求交的候选对数。内存峰值包括进程中先前的工作，平台无法测量时为 `null`。同网格直接配对时按直配单元统计候选数。最终有正面积的配对数见 `analysis.pieces`。性能数据不进入分析摘要。

用 `figure_audit` 核验清单和 `semantic_verified`，再打开产品清单中每张实际成品。新版为测量证据 v2。v1 图按当时已有证据重放。图包摘要只能证明已绑定内容，外部来源仍要由冻结快照和终解回执确认。

| 文件 | 用途 |
|---|---|
| `*.recipe.json`、`*.measurements.json` | 任务、分析摘要、版式、成品和各产品图注引用 |
| `*.support.zlib`、原值 CSV | 压缩的原始面、数值、区域与物理坐标，供离线重放 |
| `*.comparison.json` | 统计口径、覆盖、峰值归属、限制与逐测线诊断 |
| `*.pairs.csv`、`*.ecdf.csv` | 双侧单元、交片面积和有符号温差，各侧温度累计比例 |
| `*.profile-*.csv` | 原值、中心重建和交段中点、分段、方向及偏差 |
| 各产品的 `*.caption.md`、PDF、PNG 与预览 | 比较分母和方向，实际缩印、去色及色觉模拟检查 |

最终读者应能依据图和图注辨认热点是否被排除、哪里升温或降温、统计分母、发生最大偏差的位置和无法支持的结论。发布前按[出版检查](publication.md)实际查看，不根据自动通过状态代签物理结论。

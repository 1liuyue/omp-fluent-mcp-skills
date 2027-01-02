# Fluent 图件的出版检查表

<a id="presets"></a>
## 先定最终尺寸

先查用户附件或目标刊物当前的官方作者指南。记录栏目、稿件阶段、链接或附件版本、栏宽、最大高度、正文字号与分图字母、线宽、彩色模式、图种对应的分辨率与文件格式。指南未说明的条目用项目建议值并注明。没有查到原文时不能声称符合该刊规范。

不同刊物的字号要求差异很大。[Nature 制图指南](https://research-figure-guide.nature.com/figures/preparing-figures-our-specifications/)对正文和分图字母分别规定字号，强调可编辑文字与字体嵌入。[Springer 期刊示例的作者说明](https://media.springer.com/full/springer-instructions-for-authors-assets/pdf/IMMI%20Instructions%20for%20Authors_January%202022.pdf#page=8)对组合图给出 600 dpi 的要求。不要将这些示例套用到其他刊物。

| `preset` | 宽度 | 文字 | 颜色 | 导出 |
| --- | --- | --- | --- | --- |
| `sci-single-col` | 85 mm | Arial 8 pt | cividis | PDF、600 dpi PNG |
| `sci-double-col` | 180 mm | Arial 8 pt | viridis | PDF、SVG、600 dpi PNG |
| `thesis-cn` | 160 mm | Times New Roman / 宋体 9 pt | viridis | PDF、600 dpi PNG |
| `slide-16x9` | 254 mm | DejaVu Sans / 黑体 12 pt | viridis | PDF、300 dpi PNG，用于演示 |

- 单幅优先单栏。多个测面、定位和定量曲线放在一起时优先双栏。新 Run 在冻结前确定 `figures`。在 `figures[].job.publication` 明确版式，Worker 回执应与声明一致。
- 独立 `render` 任务可在 JSON 顶层写 `"publication": {"preset": "sci-single-col", "width_mm": 90, "font_size_pt": 7, "font_en": "Arial", "language": "en", "tiff": true}`。自定义范围为宽度 75–210 mm、通用字号 6–12 pt（Nature 专用规则见下文） 和西文字体 Arial、Helvetica、Times New Roman 或 DejaVu Sans。实际尺寸还需满足面板、文字与像素预算。中文用 `language: "zh"`，定制标题由作者提供。检查中文字体可用性。
- 已冻结的 Run 用交付修订登记变更。显式任务只接受声明的版式。历史宏省略 `preset` 时沿用冻结版式。跨 Run 图放在研究任务的 `figures` 内。
- 内置检查只覆盖部分要求。`journal="jfm"` 检查可测矢量线宽至少 0.5 pt 和嵌入位图的最终分辨率至少 300 dpi，`journal="nature"` 支持常用 89、183 mm 和必要时 120–136 mm 中间宽度。最高 170 mm，分图字母 8 pt 粗体正体，普通文本按 5–7 pt 检查，当前排版建议 6–7 pt。显式 `minimum_line_pt` 和 `max_height_mm` 可收紧限制。固定布局冲突时需重排或拆图后再导出。不要把栅格笔画当成已核验的矢量线。
- 规则出处参见 [JFM 作者指南](https://www.cambridge.org/core/journals/journal-of-fluid-mechanics/information/author-instructions/preparing-your-materials)和 [Nature 组图指南](https://research-figure-guide.nature.com/figures/building-and-exporting-figure-panels/)。投稿前按稿件阶段和目标期刊重新核对。

<a id="smoothing"></a>
## 平滑云图时保留哪些信息

1. **先分清图的用途。** 展示连续温度、速度模和出口组分时，默认用 `smooth`。判断阈值、局部峰值、冲击波或材料界面时查看原始场。网格质量、离散分类、壁面 y⁺ 与分段占比保留逐面数据。监控曲线、迭代极差、实验点和误差棒不做平滑。
2. **在原网格内重建标量。** 每个原面单独三角化，按相邻三角形的顶角加权求节点值，再在三角形内线性插值。保留流体区掩膜。禁止用跨孔洞的全局剖分、填零、任意外推或对导出的彩色图做模糊处理。坐标重合不保证物理连通，先核对分区、薄壁和介质边界。怀疑有零厚度隔板或间断时使用原始面值。
3. **限制平滑强度。** 仅当同图各面板都是完整矩形时，对标量做轻度高斯平滑。各面板计算短边的 3% 和平均面面积平方根的 35%，取全组最小值作为共同的 σ。切面以切割得到的三角形计面积。边缘镜像延拓，核截断于 3σ。非矩形、带孔或分离流道只保留网格内插值。放大窗口复用全图结果。跨页对照先核对 σ 和单位。
4. **固定数据依据。** 由原始量确定共享色标和统计。分别核对配方 `field_display.panels[]` 中的 `method`、`raw_range`、`display_range`，插值时还须读 `grid_shape`、`gaussian_sigma` 和 `coordinate_unit`。σ 为 0 时只做节点插值。不得把显示采样数当作求解网格数，或用图中颜色反推峰值、守恒、均匀度和超限面积。旧配方没有记录时，标明方法待核实。
5. **把变化写进图注。** 放大查看最陡梯度、近壁、孔边和网格接缝，确认没有色块、漏色、虚假极值或损失关键结构。对照原始位置及范围。若局部峰谷变弱或消失，在正文报告原始值和位置，并提供原始面值对照或说明缺项。图注可写「颜色由原始面值经顶角加权节点插值及高斯平滑得到，σ 为【数值及长度单位】。统计取自原始面值。」按实际记录删改。

独立图使用 `publication.field_display="cell"` 保留单元常值。成功重建的独立图同时保留 `-cell.png`，方法按面板索引在清单和配方的 `field_display` 中。显式选择 PyVista 或 ParaView 表面渲染时按源数据着色。已冻结 Run 不改规格，MCP 不接收额外的显示参数。研究报告需要逐面对照时可在 `study report <control-run> --plot` 加 `--field-display cell`，出口图文件名带 `-cell`。该命令也会更新研究报告和指标图，先核实任务范围和同名文件。

## 如何让对照成立

| 图种 | 要核对的数据 | 要避免的误读 |
| --- | --- | --- |
| 云图与三维定位 | 先核单位、相对原点、切面法向和交集。v4 速度图沿最长坐标轴自动取站，位置读 `sections[].origin_m`，还需核对有无截入支路。 | 截面按各自中心排版，实际位置由定位图说明。颜色默认显示插值后的速度模，曲线按原始切面面积加权。横轴是位置。 |
| 多工况截面 | 固定物理方向、长宽比与范围。研究图的局部 u、v 方向和原点读 `basis`、`center_m`，核对轴上 m 或 mm。对照网格时固定工况，反之亦然。 | 区分面值、单元值、显示插值、面积加权与质量通量加权。比较数值误差时回到原始统计，不能仅凭颜色更平滑判定网格无关。 |
| 壁面 y⁺ | 核实所有绑定壁面都有有效值，壁面图和分段统计用同一组面。五段为 <1、[1,5)、[5,30)、[30,300)、≥300。 | 按面数的百分比不代表面积占比。缺失值不能落到首段。 |
| 曲线与散点 | 单位用正体，变量按刊物规范排版。区分符号、线型和颜色。误差线写明定义、样本和窗口。 | 研究图的线段表示观测到的迭代极差，不能解释为置信区间或网格误差。出口质量流量按流入为正。 |

二维域的高宽比低于 0.12 时，自动保留全图并等比例放大左右两端，范围见 `detail_x_ranges_m`，三幅共用色标。端部仅指坐标位置，先核实端口再称为入口或出口。无高斯滤波时，局部可在同一节点场和原始三角形上重新采样，见 `field_display.detail_samples`。已有高斯滤波时沿用全域结果，不能在裁剪边界重新滤波。

扩展绘图或审图时，同量对比用共享的感知均匀色标。原始全局极值与显示范围分开记录，显示范围覆盖所有面板。线性刻度等距且小数位统一，对数标签必须能还原实际值。差值标明相减顺序，用以零为中心的对称发散色标。反向坐标轴下的向量用数据坐标方向（Matplotlib `angles='xy'`），检查单位箭头。分区接缝先查拓扑和重复顶点，不磨掉真实梯度。差值、对数和向量图需另核绘制能力。

<a id="review"></a>
## 四轮目视检查

1. **核对数据。** 与原始表或场对照单位、极值和位置。核对正负方向、切面、权重、面板顺序和色标端点。逐图查空白、裁边、漏面、伪黑缝及比例变化。
2. **在最终栏宽下阅读。** 打开 PDF，尝试选中刻度和轴名。核对 `print_qc.pdf_fonts` 和 `font_sizes_pt`，检查负号、希腊字母、上下标和中文。即使 `font_substitutions` 为空，也可能有个别字形使用备用字体。SVG 文字依赖阅读端字体，以 PDF 为准。
3. **检查缩印和灰度。** 看最小的刻度和图例能否读清，去色后线型、标记和层次是否可辨。碰撞先减刻度、换行、换栏宽或拆图。避免压缩物理坐标、隐藏极值或把字缩到指南下限以下。
4. **核对交付物。** 将 PNG 与 PDF 并排比对。核验每一个实际交付格式、配方和清单摘要。哈希能发现文件改变，不能证明读者能看懂图。某轮未完成时给出原因。

图注按“比较对象和固定条件 → 各分图含义 → 测面、单位与加权 → 关键限制”组织。示例写法为「图 3 给出相同入口条件下四处截面的速度模。（a）标出截面位置，（b）至（e）按下游方向排列，共用色标。（f）为各截面的面积平均速度，连线仅引导阅读。」按实际图件替换编号和内容。

### 成品印刷回读

对分析图逐项打开 `products` 登记的主、附图。核对 `minimum_vector_line_pt`、`maximum_vector_line_pt` 和 `stroke_advisories`，Nature 的 0.25–1 pt 建议按图元位置排查。白色衬线单列，无法可靠识别图元时保留未分类提示。JFM 的最小线宽按 [JFM 作者指南](https://www.cambridge.org/core/journals/journal-of-fluid-mechanics/information/author-instructions/preparing-your-materials) 核对。不能从可测矢量线推断全部栅格笔画。灰度下检查两条分布曲线的线型、标记和独有区纹理，确认最窄的分区也能找到区名。

2027-01-01 核对的 [Nature 最终投稿说明](https://www.nature.com/nature/for-authors/final-submission)把分图字母与其余文字分开规定。按实际稿件阶段复核。看 `print_qc.panel_letters`、`ordinary_sizes_pt`、`embedded_bitmap_dpi` 与实测线宽。分张的具体结果在 `sheets`。已测项目不能代替全部期刊要求。IJHMT、Applied Energy 等需要核对各自指南后另列未核项。

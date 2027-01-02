# Skill 详解：`journal-figure`（论文级科研出图与审图）

[← 上一个：fluent-data-offline](fluent-data-offline.md) · [返回 Skills 技能中心](README.md) · [下一个：ansys-license-recovery →](ansys-license-recovery.md)

`journal-figure` 用于从 Fluent 终解、研究结果、监控记录和外部对照表制作独立科学图件。先确定物理问题和数据依据，再按目标期刊或通用栏宽排版。可编辑文本和曲线保留矢量，密集的场图可以嵌入栅格层。

只审图时分别核清单、图像与可见内容，不渲染、不切层。原始数据需单独复核时配合 `fluent-data-offline`。受控补图按 `deliver` 准入，不重算；配方生成、清单一致和像素非空都不代表目视检查合格。[工程记忆](../memory/how-to-use-memory.md)只能提示平滑尺度与色标的适用条件。

---

## 一、按数据和用途选图

热点比较与重建诊断采用[分析任务声明](../../skills/journal-figure/references/analysis.md)。在 `job` 内用 `analysis` 替代模板槽位声明 `vizspec`。同一声明供离线 CLI、Run 交付或已核验的 Study 成员使用。共同温差来自同材交叠多边形，均温、P95、升降温比例和峰值归属从原始单元值计算。不同的统计域和显示重建偏差不能混作性能结论。独立产品各自有图注和印刷回执，测量证据 v2 带可重放几何，v1 沿用原核验规则。

- **独立投稿图**围绕一个问题组织分图。共用可比较的坐标范围与色标。时程曲线难以分辨时，另画相同时刻的差值。用线型和标记提供灰度下的区分。图注与图形分开，保留可复算的表格和来源。
- **连续场**可在原网格内插值。放大时使用同一节点场，保留孔洞和边界。涉及界面突变、激波、原始峰值和超限时回到单元或面值。壁面 y⁺ 按原始面统计，标明使用面数还是面积。
- **残差、守恒与实验数据**需要明确单位、参考状态、时钟和权重。原始缺测不能填零。比较不同网格或时间步时说明其余条件是否一致。只有站位误差时只画站位误差。
- **出版检查**包括实际毫米宽度、字号、字体嵌入、裁切、图例、色标、灰度和校样中的二次排版。未指定期刊时可用 85 mm 单栏或 180 mm 双栏，最终以目标刊物为准。内置图的标签主要为英文。

在 v4 的 `figures[]` 中用 `figure_id` 区分同宏不同截面，将 `sources`、`vizspec` 和 `publication` 放入 `job`。受控声明只引用 `self` 的 CFF 终解。Study 使用已核验的研究点名。旧宏由迁移入口解释，新任务可直接编排多区域云图、物理定位窗、矢量和原始测线。见[受控声明、版本修订与组合示例](../../skills/journal-figure/references/workflows.md)。`figure_render` 以实际发布组为单位出图，报告和 Gate 按独立 ID、来源、计划与附件哈希复核。终态诊断不能补造迭代历史。

### 从已有数据直接出图

按[完整 JSON 示例](../../skills/journal-figure/references/examples.md)准备任务。优先使用已核验的 CAS/DAT 对或终解 Run，也支持 CSV、单组 XY、TRN 残差和嵌入字段。所有引用留在任务目录内，输出选择 Run 外的新目录。

```powershell
omp-fluent render plane.json --check
omp-fluent render plane.json --out proof
```

预检核对实际字段、切面、数量、单位和范围。默认绘图器可保留连续场的原始单元对照。指定 ParaView 时两条命令均加 `--backend paraview`，可执行文件优先读取本机配置，再查 PATH。预检无法证明驱动能生成图片，须复核实际回执和图件。

文件型任务默认导出双栏出版图。嵌入数据沿用原 PNG 入口，显式给 `publication` 启用出版导出。检查 PNG、PDF、预设支持的 SVG、可选 TIFF、灰度图、图注、定量 CSV、配方和清单。批次部分失败返回 `partial` 和非零退出码。独立结果不进入受控清单。

详见[选图与数据核验](../../skills/journal-figure/references/data.md)、[场图](../../skills/journal-figure/references/field-visualization.md)、[图表与宏](../../skills/journal-figure/references/charts.md)、[后端排错](../../skills/journal-figure/references/backends.md)、[出版检查表](../../skills/journal-figure/references/publication.md)和[质检](../../skills/journal-figure/references/quality-control.md)。

---

## 二、真实成品样张预览

- [单栏温度场样图 PDF（85 mm）](../assets/heated-channel.pdf) · [高清 PNG](../assets/heated-channel.png)
- [双栏三维速度截面定位与曲线 PDF（180 mm）](../assets/velocity-sections.pdf) · [高清 PNG](../assets/velocity-sections.png)
- [双栏四工况出口组分共享色标对比 PDF（180 mm）](../assets/outlet-comparison.pdf) · [对照原始面值 PDF](../assets/outlet-comparison-cell.pdf)
- 详细排版参数、平滑规则与四轮目视检查表：[`skills/journal-figure/references/publication.md`](../../skills/journal-figure/references/publication.md)

---

## 三、给用户的典型自然语言触发 Prompt

```text
请使用 journal-figure 技能处理【已有计算目录或研究目录】，只读原始结果，不要重算。
我想用这组图回答【核心研究问题】，目标投稿版式为【期刊名称与单栏/双栏要求；不确定就用通用双栏 180 mm】，图中文字用【英文 / 中文】。

请按以下要求交付：
1. 先核实已有终解、物理量、测面位置和可直接渲染的模板，把期刊硬性要求与建议值分开告诉我；按本次交付范围自主出图，保留旧图另存新图。
2. 连续云图平滑显示，同组采用相同物理平滑尺度、视角、比例与完整色标；统计与极值严格按原始数据计算，若平滑削弱局部峰值请附原始面值对照并在图注说明。
3. 按最终印刷尺寸完成字体嵌入、刻度、图例与灰度可读性检查，交付可选中文字的矢量 PDF、600 dpi PNG、可直接放入论文的图注、数据来源及核验清单。
```

> 完整投稿出图 Prompt 也可从 [**通用 Prompt 库 · 期刊投稿图**](../prompts/05-offline-audit-and-figures.md#figures) 复制。

## 面板测量、比较与分张

用 `publication.purpose` 声明插值或热点比较，`composition=adaptive` 允许重排，`allow_split` 允许分张，`distribution_regions` 指定需出面积加权分布的区域。参见[示例与受控修订](../../skills/journal-figure/references/workflows.md)。分张、图注引用、显示网格及逐单元权重属于原图件的发布组。核验时查 `semantic_verified`，历史未测项目保留未核状态。

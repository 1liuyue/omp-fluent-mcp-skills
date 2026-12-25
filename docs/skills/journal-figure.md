# Skill 详解：`journal-figure`（论文级科研出图与审图）

[← 上一个：fluent-data-offline](fluent-data-offline.md) · [返回 Skills 技能中心](README.md) · [下一个：ansys-license-recovery →](ansys-license-recovery.md)

`journal-figure` 负责把已保存的 Fluent 终解或多工况研究数据，转化为**直接满足学术期刊投稿要求**的矢量 PDF（可选中文字）与 600 dpi 高清 PNG，并执行严格的保真核验与四轮目视检查。

AI 在交付时核对 L5 的[工程记忆建议](../memory/how-to-use-memory.md)。离线审图可直接查平滑尺度和共享色标的适用条件，保留原始数据的极值和统计口径。

---

## 一、核心亮点：既美观，又绝不造假

- **平滑显示 vs. 原始统计严格分离**：
  - 温度、速度、浓度等连续云图默认在原网格内做节点插值与统一物理尺度平滑，彻底消除难看的“网格马赛克色块”。
  - **所有均值、极值、均匀度与超限判定严格基于原始数据计算**；如果平滑会削弱局部峰谷，主动附原始面值对照图并在图注中如实披露平滑方法与尺度。
  - 网格图、壁面 $y^+$、残差与实测散点一律保留原始值，绝不模糊截图或跨壁面插值。
- **按真实印刷栏宽排版**：支持英文/中文单栏（85 mm）、双栏（180 mm）等标准预设，检查嵌入字体、负号、上下标、刻度防碰撞与灰度打印可读性。
- **内置 4 类受控渲染模板**（面向已验证的 v2 Run / 研究）：
  1. `contour_2d`：二维温度或速度模云图（支持全局 + 局部等比例放大）。
  2. `geometry_locator_sections`：三维截面定位图 + 多个共享色标速度截面 + 面积平均速度沿程曲线。
  3. `multi_branch_shared_colorbar`：同一 Run 内多截面/多支路共享色标对比。
  4. `boundary_layer_yplus_panel`：壁面 $y^+$ 分布与按面数统计的 5 区间占比。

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
1. 先核实已有终解、物理量、测面位置和可直接渲染的模板，把期刊硬性要求与建议值分开告诉我；如需写入交付目录，先申请本次出图（deliver）权限由我独立批准，保留旧图另存新图。
2. 连续云图平滑显示，同组采用相同物理平滑尺度、视角、比例与完整色标；统计与极值严格按原始数据计算，若平滑削弱局部峰值请附原始面值对照并在图注说明。
3. 按最终印刷尺寸完成字体嵌入、刻度、图例与灰度可读性检查，交付可选中文字的矢量 PDF、600 dpi PNG、可直接放入论文的图注、数据来源及核验清单。
```

> 完整投稿出图 Prompt 也可从 [**通用 Prompt 库 · 期刊投稿图**](../prompts/05-offline-audit-and-figures.md#figures) 复制。

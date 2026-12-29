---
id: omp-public/concepts/mesh-quality-standards
aliases: [网格质量, 网格要求, 正交质量, 正交性, 负体积, 负容积, 最小正交, 偏斜度, 歪斜度, 多面体角偏斜度, 纵横比, 长宽比, 狭缝网格, 流道至少, 负体积单元, mesh quality, negative volume, orthogonal quality, inverse orthogonal quality, aspect ratio, skewness]
kind: concept
title: 网格质量指标、极值和坐标单位
stage: [L2, L3, L4]
tags: [mesh, orthogonal-quality, skewness, aspect-ratio, bbox-raw]
summary: Fluent 通用建议为最小正交质量 > 0.01，多数流动的三角形或四面体网格最大偏斜度 < 0.95。另按冻结 MeshProfile 核对极值。定位坏单元、窄隙、尺寸突变和强梯度区，区分原生读数与离线诊断。
applies_to: [all]
---

# 网格质量指标、极值和坐标单位

## 先排除无效网格

- `min_cell_volume` 是最小有符号单元体积。零体积、负体积或非有限体积按 `BLOCKED` 处理。未取得体积时该项为 `UNKNOWN`。不要取绝对值修正翻转单元。
- 坐标单位不明时保留 `bbox_raw` 和 `coord_unit="unknown"`。用已知尺寸核对导入缩放、方向、连通域、边界角色和接口覆盖。出现 `____` 等异常区域名时查 [STEP 名称问题](../pitfalls/PF-MESH-NONASCII-STEP.md)，只处理工作副本。

## Fluent 2024 R2 如何看数值

下表是 [User's Guide §6.2.2](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_GridQuality.html) 的**通用设计建议**。放行另查[五种冻结预设的限值](../contracts/mesh-to-solve.md)。

| 检查项 | 手册建议与适用范围 | 复核重点 |
| --- | --- | --- |
| `min_orthogonal_quality` | 所有单元类型最小值 **> 0.01**，平均值应明显更高 | 越接近 1 越好。定位低值簇，检查扭曲棱柱、狭缝和耦合壁两侧 |
| `max_skewness` | 多数流动的三角形或四面体网格最大值 **< 0.95**，平均值应明显更低 | 越接近 0 越好。检查高值是否在分离起点、射流、激波或温度梯度大处。不能把 0.95 当成所有单元类型的统一上限 |
| `max_aspect_ratio` | 随流动方向性判断，手册没有给所有工况同一上限 | 贴壁层沿壁拉伸可合理。若长边跨越强梯度、层间伸长比突变或单元扭曲，需局部复查 |
| 通道与过渡区 | 一般流道横跨至少 5 个单元，实际往往需要更多 | 沿最窄有效截面数格，检查相邻体积突变、面翘曲和剪切层。5 格不能证明速度或传热已解析 |

例如内流稳态 RANS 的最小正交质量 0.08 高于手册参考值，但低于项目的 0.10，门禁该项 `FAIL`。反过来，FTM 四面体网格最大偏斜度 0.955 在项目 0.96 以内，仍超出上述通用建议。保留两项判断，说明最差位置和对目标量的影响，不能用均值或舍入后的显示值代替极值。

## 同名或相近指标如何辨认

1. **正交性与正交质量**。默认定义下，正交性取各面法向与中心连线方向余弦的最小值，涉及单元中心到面心、到相邻单元中心两种连线。四面体、棱柱和金字塔的正交质量取正交性与 `1 − cell skewness` 的较小值。六面体、多面体直接用正交性。增强定义还考虑局部扭曲、凹陷与面法向变化，适合评估薄棱柱。比较前记录采用的定义。
2. **反正交质量与偏斜度**。`Inverse Orthogonal Quality = 1 − Orthogonal Quality`。一般不能据此反推等角偏斜度。含多面体时，项目 `native_gate` 对 `max_skewness` 使用 `max(1 − min_orthogonal_quality, 非多面体最大等角偏斜度)`，核对 `skewness_basis`。任一输入缺失都不能按 0 补齐。
3. **纵横比**。Fluent 在质心到各面的法向距离和到各顶点的距离中取最大与最小之比。理想正方形可报约 1.414，正立方体约 1.732。不要按最长边除最短边解释。见[官方指标定义 §6.3.3.4](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/tgd_user_report.html)及[正方形实测记录](../pitfalls/PF-SP0-QUAD-ASPECT-RATIO-SQRT2.md)。
4. **证据来源**。Fluent 求解模式的 `Report Quality` 默认给最小正交质量和最大纵横比，不能从中推断偏斜度。详细报告可按区域定位。离线 CFF 的 `min_face_alignment`、`max_dual_offset_ratio`、`max_radial_aspect` 仅辅助定位，不能替代原生三项。见[报告详细程度](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_tcl/x1-60006.html)。

## 转入求解前

按[工况预设](../presets/mesh-profiles.md)和[网格放行条件](../contracts/mesh-to-solve.md)列出每项来源、极值、限值和结论。另记最差区域、超限个数及总数。窄隙先查[棱柱层挤占](prism-layer-design.md)，分离先查上游边界层，混合先查剪切层两侧。修订后重新验收。取得可比解后再看[实际 y⁺](yplus-wall-treatment.md)和[网格敏感性](grid-convergence-index.md)。

参考 [Fluent 网格报告](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/tgd_user_report.html)。

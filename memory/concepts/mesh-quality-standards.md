---
id: omp-public/concepts/mesh-quality-standards
aliases: [网格质量, 正交质量, 负体积, 负容积, 最小正交, 网格偏斜度, 多面体角偏斜度, 单元纵横比, negative volume]
kind: concept
title: 网格质量指标、极值和坐标单位
stage: [L2, L4]
tags: [mesh, orthogonal-quality, skewness, aspect-ratio, bbox-raw]
summary: 最小体积、最小正交质量、最大偏斜度与最大纵横比用各自的定义和极值。区分原生测量与几何诊断。体积非正时停止，单位未确认时保留 bbox_raw。
applies_to: [all]
---

# 网格质量指标、极值和坐标单位

## 先确认来源

- `min_cell_volume` 是最小有符号单元体积。零体积、负体积或非有限体积按 `BLOCKED` 处理。未取得体积时该项为 `UNKNOWN`。不要取绝对值修正翻转单元。
- `min_orthogonal_quality` 越低越值得排查。它与单元类型及采用的正交质量定义有关。记录最差单元及邻域，避免用平均值掩盖低值区。
- `max_skewness` 越高表示最差形状偏离理想形状越多。项目含多面体的原生检查还要计入正交质量的补量。离线面心偏移比与 Fluent 等角偏斜度定义不同。
- `max_aspect_ratio` 反映单元伸长度。结合方向、近壁层、梯度与工况看，不能从单个数值判断所有网格。

坐标单位不明时保留 `bbox_raw` 和 `coord_unit="unknown"`。核对已知尺寸与导入缩放后才换算为米。出现 `____` 等异常区域名时核对边界绑定和 `PF-MESH-NONASCII-STEP`，确认原因后在工作区处理副本，不改源输入。

## 转入求解前

查[工况预设表](../presets/mesh-profiles.md)选择标准。按[网格放行条件](../contracts/mesh-to-solve.md)对照实测极值、单位、区域和本次回执。网格质量只反映几何与数值适用性的一部分，网格敏感性需在有可比解后另行评估。

参考 [Fluent 网格报告](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/tgd_user_report.html)。

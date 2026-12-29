---
id: omp-public/concepts/prism-layer-design
kind: concept
title: 边界层网格的层数、增长率、总厚度与狭缝检查
aliases: [棱柱层, 边界层层数, 边界层几层, 边界层多少层, 边界层增长率, 膨胀层, 边界层总厚度, 棱柱层截断, 层间增长率, 双侧间隙, prism layers, inflation layers, growth rate, mesh-layers]
stage: [L1, L2, L4]
tags: [prism-layers, inflation, growth-rate, boundary-layer, mesh-layers]
summary: 按首层全厚、增长率与层数计算末层和总厚度，检查双侧间隙、核心区过渡和局部塌层。常规壁湍流看边界层内实际单元数与覆盖，转捩有更严格的增长率建议。
applies_to: [all]
---

# 边界层实际覆盖了多少层网格

先从[壁面处理](yplus-wall-treatment.md)选首层目标。**首层决定贴壁取样位置，总厚度决定棱柱层能延伸到哪里**。在最窄间隙、分离上游、再附着和热负荷集中处分别做法向剖面。

## 设计与生成后应核对的量

| 情形 | Fluent 2024 R2 建议 | 如何检查 |
| --- | --- | --- |
| 常规 RANS 壁面边界层 | 层内约 10 个单元是起点，约 20 个更理想。非结构网格可从 10–20 层或更多棱柱设计 | 有独立外缘时，结构化层应越过外缘。手册另建议约 15 个或更多**节点**落在层内，区分节点数、实际单元数与生成器请求层数 |
| Transition SST | [最大 y⁺ ≤ 1，法向增长率 < 1.1](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_turb_sst_grid.html) | 短分离泡还需流向加密。平板研究的流向点数不能直接移到任意几何 |
| 狭缝、充分发展内流或两侧边界层已合并 | 两侧没有独立的外缘时，按完整速度和温度剖面评估 | 防止棱柱相撞、局部截断或中间只剩少量畸变单元。按[通道与质量要求](mesh-quality-standards.md)核对最窄处 |

依据为 [Theory Guide §4.18.1](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_turb_near_wall_overview.html) 和 [User's Guide §15.2.1](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_turb_choosing.html)。普通 RANS 需平滑过渡，不能将转捩的增长率上限套给所有流动。

## 从首层算到核心区

对连续等比层，首层**全厚**为 $h_1$，法向相邻层厚比为 $r$，层数为正整数 $N$，同一长度单位下有

$$
h_N=h_1r^{N-1},\qquad
H=\sum_{i=1}^N h_i=
\begin{cases}
h_1(r^N-1)/(r-1),& r\ne 1,\\
Nh_1,& r=1.
\end{cases}
$$

1. 用 $H$ 与预估的边界层厚度对比，用 $h_N$ 与相邻核心单元**法向尺寸**对比。减半首层、保持层数与增长率不变，会同时减半末层和总厚度。需要重新配层。
2. 沿局部间隙检查 $H_A+H_B<g$，其中 $g$ 是两壁净距。还要给核心过渡留空间。曲率、尖角和局部收缩可能使实际生成的层数更少。单侧铺层或两侧参数不同时分别计算。
3. 项目 `omp-fluent mesh-layers <config.json>` 用 SI 量和湍流平板估算，要求 `1 < growth ≤ 2`、`1 ≤ max_layers ≤ 100`。这是输入范围。工具按双侧对称假设检查 `2H ≥ gap_m` 时返回 `blocked`。`advisory` 仍需检查 `outer_target_reached`，它只表示能否达到指定末层尺寸。

**可复算示例**。以下是假设参数，目标是检查层数上限的影响。

```json
{
  "velocity_m_s": 10, "length_m": 1,
  "density_kg_m3": 1, "viscosity_pa_s": 0.00001, "target_yplus": 1,
  "growth": 1.15, "max_layers": 20, "outer_height_m": 0.001, "gap_m": 0.02
}
```

估算首层 46.76 μm，20 层共 4.790 mm。双侧总厚小于 20 mm，但末层仅约 0.665 mm，达不到 1 mm 目标，`outer_target_reached=false`。不能仅凭间隙充足认定过渡平滑。

## 有解后的局部复核

沿壁面多处取速度、湍流黏度与温度剖面。对外缘清晰的附着边界层，可用湍流黏度峰值离壁距离的两倍粗估外缘，再与速度剖面对照。多峰、分离或两侧合并时放弃此估法。分别报告实际层数、局部厚度、末层跳变、[分壁面 y⁺](yplus-wall-treatment.md) 和目标量敏感性。热问题还要检查[壁温和热通量](thermal-wall-interface.md)，不能只看速度层。

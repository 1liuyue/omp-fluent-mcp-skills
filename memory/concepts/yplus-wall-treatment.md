---
id: omp-public/concepts/yplus-wall-treatment
aliases: [首层高度, 第一层高度, 第一层厚度, 第一层网格, 近壁网格, 边界层厚度, y+, y plus, y-plus, wall treatment]
kind: concept
title: 壁面 y⁺、首层网格高度与壁面处理
stage: [L1, L2, L3, L4]
tags: [yplus, boundary-layer, turbulence, wall-treatment, sst, k-epsilon, les, rsm, audit]
summary: y+ 由首层单元中心到壁面的法向距离和摩擦速度决定。首层全厚约为中心距两倍只适用于近似对称的正交层。按壁面处理选目标，再用实际解检查分布。
applies_to: [all]
---

# 壁面 y⁺、首层网格高度与壁面处理

## 预估首层厚度

$y_P$ 是第一层单元中心到壁面的法向距离。用壁面剪应力的大小定义摩擦速度，避免反向剪切产生负数开方。

$$
u_\tau=\sqrt{\frac{\lvert\tau_w\rvert}{\rho}},\qquad
y^+=\frac{u_\tau y_P}{\nu},\qquad \nu=\frac{\mu}{\rho}
$$

目标 $y^+$ 给定且 $u_\tau>0$ 时，$y_P=y^+\nu/u_\tau$。近似正交、中心在半厚处的首层才有 $h_0\approx 2y_P$。项目的 `operating_scales` 使用湍流平板摩阻估算初始尺寸。分离、再附着和强压梯区要用实际解复查。壁面剪切趋零时，小 y⁺ 本身不能证明网格足够细。

## 按壁面处理选目标

- 标准壁面函数通常希望首层中心在对数区，常用 30 至 300 作初筛。上限随流动而变。可扩展壁面函数会限制壁面律中的 $y^*$，不能据此推断真实 $y^+$ 已达标。
- SST 近壁解析、增强壁面处理的细网格分支及关注摩阻、传热或转捩的计算，可从 $y^+\approx1$ 设计起步。还要核查层数、增长率、总厚度与热边界层。混合壁面处理在缓冲区的行为取决于模型，不能一律判失败。
- RSM 取决于所选壁面处理。壁面解析 LES 还需检查流向、展向和时间分辨率。壁面模化 LES 和混合 RANS/LES 应按所用模型设置。

## 项目如何统计

`audit_yplus` 按有效样本个数统计以下互斥区间。若需要面积占比，须另用壁面面积加权。

| 字段 | y⁺ 区间 |
| --- | --- |
| `resolved_le_1` | [0, 1] |
| `viscous_sublayer_1_to_5` | (1, 5] |
| `buffer_5_to_30` | (5, 30) |
| `log_law_30_to_300` | [30, 300] |
| `too_coarse_gt_300` | (300, +∞) |

- `low_re` 要求中位数 ≤ 1 且第 95 百分位数 ≤ 5。
- `wall_function` 要求缓冲区占比 ≤ 15%，超过 300 的占比 ≤ 5%。
- `yplus_insensitive` 对应上限为 25% 和 5%。后两项检查均不能保证多数点落在对数区，需另查过低的点。
- 没有有限样本时返回 `UNKNOWN`。有有限样本但包含负数或非有限值时返回 `FAIL`。

这些是本项目的筛查规则。模型原理见 [Fluent 壁面处理](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/ch04s18s02.html)。

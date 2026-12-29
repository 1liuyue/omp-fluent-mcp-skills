---
id: omp-public/concepts/yplus-wall-treatment
aliases: [首层高度, 首层厚度, 第一层高度, 第一层厚度, 第一层网格, 近壁网格, 贴着管壁, 第一排格子, 壁面函数, 壁函数, 增强壁面处理, 可扩展壁面函数, 非平衡壁面函数, 近壁处理, 缓冲层, 转捩模型, y+, y plus, y-plus, y*, wall treatment, wall function, wall functions, wall spacing, first layer height, Wall Yplus, scalable wall functions, Transition SST, EWT, Menter-Lechner, Spalart-Allmaras, WRLES, WMLES]
kind: concept
title: 壁面 y⁺、首层网格高度与壁面处理
stage: [L1, L2, L3, L4]
tags: [yplus, boundary-layer, turbulence, wall-treatment, sst, k-epsilon, les, rsm, audit, low_re, wall_function, yplus_insensitive]
summary: y+ 按实际壁面处理选。传统壁面函数瞄准对数区，通常从 30 以上考虑。SST、SA、EWT 等精细解析从约 1 起步。Transition SST 建议最大值 ≤ 1、法向增长率 < 1.1。分壁面核对分布、层数和目标量，区分 y* 限制与实测 y⁺。
applies_to: [all]
---

# 壁面 y⁺、首层网格高度与壁面处理

## 先确认模型、壁面处理和目标量

按流体侧无滑移壁分区。先读回实际模型和近壁选项，再看目标是压降、摩阻、分离位置、壁面热流还是转捩。压力基或密度基、SIMPLE 或 Coupled、稳态或瞬态均不能单独确定 y⁺。以下是 Fluent 2024 R2 的设计依据，项目统计规则在文末。

| 模型与实际设置 | 首层设计与解后检查 | 易错处 |
| --- | --- | --- |
| 层流 `laminar` | 无湍流壁函数 y⁺ 门槛。用速度、温度剖面及壁面梯度的加密敏感性判断 | 零迎角、零压梯层流平板可用 $y_P\sqrt{U_\infty/(\nu x)}\le 1$ 初估，$x>0$ 为距边界层起点的流向距离。见[式 6–3](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_GridQuality.html) |
| 标准、RNG、Realizable k–ε 或适用的 ε 型 RSM，配 Standard Wall Functions | 首层中心放在对数区，通常以 y⁺ **> 30** 设计。30–300 可作初筛，实际对数区上限随 Re 变化 | 5–30 的大片缓冲区要复查。低 Re、窄缝或强分离时可能没有足够宽的对数区，不能单靠放粗网格补救 |
| Non-Equilibrium Wall Functions | 仍以对数区、通常 > 30 为目标 | 含压力梯度修正，适合评估冲击、再附着等情形。强逆压梯度和大分离仍可能超出假设 |
| Scalable Wall Functions | 走壁函数路线仍以对数区为设计起点。允许局部细网格 | 限制的是壁面律中的 y*，并未解析被跨过的黏性底层。不能把 11.225 当成实测 y⁺ 的下限 |
| k–ε 配 Enhanced Wall Treatment（EWT）或 Menter–Lechner（ML-ε），以及支持 EWT 的 RSM | 解析近壁或关注换热时取 **y⁺ ≈ 1**。EWT 细网格使用两层模型，ML-ε 采用另一种低 Re 处理 | 粗细网格间有过渡能力。若落在缓冲区，做局部加密对比。ML-ε 的可选模型与 EWT 不完全相同 |
| 标准、BSL、SST k–ω 等 ω 型模型 | 默认 y⁺ 不敏感处理。精细网格瞄准 **≈ 1**，低 Re 分支 < 5，高 Re 分支 > 30，中间混合 | `correlation` 与 `tabulated` 都要保证边界层整体分辨率。y⁺ 为 20 不能直接判失败，也不能据此宣称解析到底 |
| Spalart–Allmaras（SA） | Fluent 默认 y⁺ 不敏感，精细解析摩阻或换热以 **≈ 1** 起步 | 检查法向层数、逆压梯度和分离，粗糙壁另查修正方法 |
| Transition SST（γ–Reθ） | [最大 y⁺ ≤ 1，法向增长率 < 1.1](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_turb_sst_grid.html) | 看最大值和流向分辨率，特别是短分离泡。还要核对[入口扰动衰减](turbulence-intensity.md)。常规 SST 的混合能力不能替代转捩网格检查 |

依据为 [User's Guide §15.2.1.11 及网格建议](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_turb_choosing.html)、[Theory Guide §4.18.1 总览](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_turb_near_wall_overview.html)、[§4.18.2 ε 型](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/ch04s18s02.html)和 [§4.18.3 ω 型](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/section_kbf_dl4_vvb.html)。有[壁面粗糙度](wall-roughness.md)时先核对兼容性。高 Pr 流体要单独检查热边界层。

**平台范围**。当前 v2/v3 流动规格列出 `laminar`、`sst-k-omega`、`k-epsilon-realizable`、`spalart-allmaras`。`enhanced_wall=true` 仅配 `k-epsilon-realizable`。未指定此项时需确认实际壁面处理。其余模型用于方案评估与外部结果复核，不能把手册选项直接当成已获实机验证的规格字段。

## 尺度解析模拟还要核对三个方向

按 [User's Guide §15.2.3–4](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_turb_choosing.html) 区分以下情形。$\Delta s^+=\Delta s\,u_\tau/\nu$ 表示网格间距的壁面单位，记录法向间距的具体取法，避免与单元中心距混用。

- 壁面解析 LES 在流向、法向、展向的典型间距尺度分别为 $\Delta x^+\approx40,\ \Delta y^+\approx1,\ \Delta z^+\approx20$。切平面上方向难以区分时，两切向均按约 20 评估。
- IDDES、SBES **采用 WMLES 模式时**，两切向间距约为当地边界层厚度的 0.05–0.1 倍，$\Delta y^+\approx1$，层内约 30 个节点。混合方法中维持 RANS 的附着壁区按所用 RANS 处理。不能将该组数字泛化到所有壁面模化 LES。
- 主涡解析区还要看网格各向同性与[时间步和 CFL](transient-time-step.md)。单个 y⁺ 值不能证明解析到目标频率。

## 预估首层厚度

$y_P$ 是第一层单元中心到壁面的法向距离。用壁面剪应力的大小定义摩擦速度，避免反向剪切产生负数开方。

$$
u_\tau=\sqrt{\frac{\lvert\tau_w\rvert}{\rho}},\qquad
y^+=\frac{u_\tau y_P}{\nu},\qquad \nu=\frac{\mu}{\rho}
$$

目标 $y^+$ 给定且 $u_\tau>0$ 时，$y_P=y^+\nu/u_\tau$。近似正交、中心在半厚处的首层才有 $h_1\approx 2y_P$。例如 $\nu=1.5\times10^{-5}\,\mathrm{m^2/s}$、$u_\tau=0.5\,\mathrm{m/s}$，目标 1 对应中心距 30 μm、首层全厚约 60 μm。同样物性和摩擦速度下，目标 50 对应全厚约 3 mm，还要验证是否容得下足够层数。

项目 `physics_check` 调用的 `operating_scales` 以湍流平板 $C_f=0.058\,\mathrm{Re}^{-1/5}$、$u_\tau=U\sqrt{C_f/2}$ 预估。`first_layer_height_m` 已是首层全厚。对分离、强压梯、粗糙壁或物性变化大的流动，按局部解重新检查。壁面剪切趋零时，小 y⁺ 本身不能证明网格足够细。

**为什么要区分两种壁面单位**。ε 型标准壁面律采用 $y^\ast=C_\mu^{1/4}\sqrt{k_P}\,y_P/\nu$，$k_P$ 为首层湍动能。平衡湍流边界层内 $y^\ast$ 和 $y^+$ 才近似相等。标准处理按 $y^\ast$ 在 11.225 附近切换公式，可扩展处理用 $\max(y^\ast,11.225)$。公式切换点、对数区网格建议和实测 `Wall Yplus` 应分别记录。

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
- `yplus_insensitive` 对应上限为 25% 和 5%。按解析目标或壁函数目标分别解释低值，不能从比例条件反推实际采用的模型。
- 没有有限样本时返回 `UNKNOWN`。有有限样本但包含负数或非有限值时返回 `FAIL`。

**反例**。全是 1 的样本可以满足 `wall_function` 两个比例条件，但对数区占比为零。99 个 0.8 和 1 个 8 可以满足 `low_re` 统计要求，但最大值 8 已超出 Transition SST 建议。机械检查结果不能替代模型适用性判断。

**实测复核**。按工况、壁区和物理时间窗报告有效面数、缺失数、最小值、中位数、P95、最大值及各区间占比。局部绘出超限位置并结合壁面剪切、热流和分离线核对。若算面积占比，分母用同一有效壁区面积，另报缺失面积。

`validation_audit(mode="yplus", ...)` 对传入样本筛查，显式选择 `wall_treatment`。受控低 Re 路线可另查 `mesh_audit(run_dir=..., profile="low_re_feedback")` 的分壁面 `SV_WALL_YPLUS`、`target_p95` 和预算。该建议按面数统计，假定摩擦速度暂时不变，首层缩放因子限制在 0.5–1。`hold` 仅表示不建议继续减薄。修订需复算[棱柱层总厚度](prism-layer-design.md)，重新验证网格及目标量。

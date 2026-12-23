---
id: omp-public/concepts/yplus-wall-treatment
aliases: [首层高度, 第一层高度, 第一层厚度, 第一层网格, 近壁网格, 边界层厚度, y+, y plus, y-plus, wall treatment]
kind: concept
title: 壁面 y+ 概念、边界层分区与不同湍流模型精度要求
stage: [L1, L2, L3, L4]
tags: [yplus, boundary-layer, turbulence, wall-treatment, sst, k-epsilon, les, rsm, audit]
summary: 壁面 y+ 定义为无量纲壁面距离（首层高度 h0 = 2*y_P）；不同湍流模型与壁面处理（SWF/Scalable/EWT/Low-Re/LES）对 y+ 区间有严格要求，均须避开 5<y+<30 缓冲层。
applies_to: [all]
---

# 壁面 $y^+$ 概念与不同湍流模型精度要求

## 1. 物理定义与首层网格高度换算

- **无量纲壁面距离 $y^+$**：
  $$y^+ = \frac{\rho \, u_\tau \, y_P}{\mu}, \qquad u_\tau = \sqrt{\frac{\tau_w}{\rho}}$$
  其中 $y_P$ 为**第一层网格单元质心到壁面的法向距离**，$\tau_w$ 为壁面切应力，$u_\tau$ 为摩擦速度。
- **首层网格总高度**：由于 Fluent 采用单元中心有限体积法，第一层网格总高度 $h_0 = 2 \, y_P$（可在 L1 阶段通过 `physics_check` / `operating_scales` 预估）。

## 2. 边界层经典分区与代码互斥核验区间（与 `audit_yplus` 对齐）

| 分段键名 | $y^+$ 区间 | 边界层区域与物理含义 |
| --- | --- | --- |
| `resolved_le_1` | $y^+ \le 1$ | 粘性底层核心区（低雷诺数解析、精确传热/分离/转捩/LES 首选） |
| `viscous_sublayer_1_to_5` | $1 < y^+ \le 5$ | 粘性底层上缘（满足线性律 $u^+ = y^+$，可接受过渡区） |
| `buffer_5_to_30` | $5 < y^+ < 30$ | **缓冲层**：粘性与湍流应力相当，线性律与对数律均失效，**所有策略均应尽量规避** |
| `log_law_30_to_300` | $30 \le y^+ \le 300$ | 对数律层（标准/可扩展壁面函数目标区，最佳 $30\text{–}60$） |
| `too_coarse_gt_300` | $y^+ > 300$ | 首层过粗（常规工况壁面剪切与传热失真） |

## 3. Ansys Fluent 各湍流模型与壁面处理的 $y^+$ 精度要求

| 湍流模型 | 壁面处理选项 | 目标 $y^+$ 区间 | 工程精度要点与避坑提示 |
| --- | --- | --- | --- |
| **SST $k$-$\omega$ / GEKO** | 自动 $y^+$ 不敏感（默认） | **推荐 $y^+ \le 1$**（可接受 $\le 5$）；粗网格自动过渡至 $30\text{–}300$ | 涉及**传热（CHT）、流动分离、逆压梯度、精确阻力**时强烈要求 $y^+ \approx 1$ |
| **Transition SST**（四方程转捩） | 低雷诺数直接解析 | **严格 $y^+ \le 1$**（理想 $0.5\text{–}1$） | 必须解析层流边界层与转捩点，严禁使用壁面函数 |
| **Standard / Realizable / RNG $k$-$\varepsilon$** | **Standard Wall Function (SWF)** | **$30 \le y^+ \le 300$**（最佳 $30\text{–}60$） | 首层质心若掉入 $y^+ < 11$ 会导致壁面切应力与湍流严重失真 |
| **Standard / Realizable / RNG $k$-$\varepsilon$** | **Scalable Wall Function** | 任意细网格可用（内部强制 $y^* \ge 11.225$） | 防止局部加密跌破 $y^+=11$ 报错，但本质仍是**模化而非解析**粘性底层 |
| **Standard / Realizable / RNG $k$-$\varepsilon$** | **Enhanced Wall Treatment (EWT)** | **推荐 $y^+ \approx 1$**（严格 $\le 5$） | 两层混合模型，$y^+ \approx 1$ 直接解析粘性底层，粗网格平滑过渡为壁面函数 |
| **Spalart-Allmaras**（单方程） | $y^+$ 不敏感壁面处理 | **$y^+ \le 1$** 或 **$30 \le y^+ \le 300$** | 外流气动常用，严禁大面积落入 $5 < y^+ < 30$ 缓冲层 |
| **RSM**（雷诺应力模型） | SWF / Scalable / EWT | 随所选壁面处理（SWF: $30\text{–}300$；EWT: $\approx 1$） | 强旋流、强曲率与二次流首选，壁面要求与所选壁面函数一致 |
| **Wall-Resolved LES / SBES** | 直接解析近壁涡结构 | **严格 $y^+ \le 1$**（且流向 $\Delta x^+ \approx 50\text{–}150$、展向 $\Delta z^+ \approx 15\text{–}40$） | 壁面模化 LES（WMLES）可放宽，但须遵循对应 WMLES 网格规范 |

## 4. 关键工程红线与核验标准

1. **传热 / 共轭传热（CHT）红线**：对于 $Pr \ge 1$ 的常见流体（空气、水、油），热边界层比速度边界层更薄，计算壁面热流或 Nusselt 数时**一律优先 $y^+ \le 1$**。
2. **大尺度高 $Re$ 工业折中前提**：超大尺度管道/烟囱等仅关注宏观主流分布（不考核精确壁面传热/摩阻）时，SWF 须确保几乎全部壁面 $y^+ > 30$（规避缓冲层），若局部超过 300 须结合实测趋势交叉验证并明确记录局限性。
3. **自动审计判据（`audit_yplus`）**：
   - `low_re`：中位数 $y^+ \le 1$ 且 P95 $y^+ \le 5$。
   - `wall_function`：缓冲层占比 $\le 15\%$ 且 $>300$ 占比 $\le 5\%$。
   - `yplus_insensitive`：缓冲层占比 $\le 25\%$ 且 $>300$ 占比 $\le 5\%$。
   - 任意负值或 `NaN`/`Inf` 直接判 `FAIL`；无有效数据诚实判 `UNKNOWN`。

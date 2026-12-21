---
id: omp-public/heuristics/discretization-warmup-and-stat-conventions
kind: heuristic
title: 空间离散稳健预热策略与截面统计口径冻结规范
stage: [L3, L4]
tags: [discretization, simple, warmup, hotr, statistics, rsd, ddof]
summary: 默认 Hybrid 初始化 + 直接二阶迎风（必要时开 HOTR）；仅在复杂/易发散算例初段条件触发“一阶短步预热 → 二阶精算”，严禁把一阶结果当终解；截面统计须显式冻结 ddof 与被平均物理量。
applies_to: [all]
---

# 空间离散稳健预热策略与截面统计口径冻结规范

## 1. 空间离散与预热优先顺序（遵循 Ansys Fluent User's Guide）

1. **常规算例（默认首选）**：采用 `Hybrid Initialization` + 直接使用 **Second-Order Upwind**（配合 Pseudo Time Method，必要时开启 High Order Term Relaxation `HOTR`）开算，无需无故降阶。
2. **复杂/易发散算例（条件触发）**：当存在强旋流、大分离/回流、高马赫数、复杂非结构网格或初场与真实解偏差极大，直接开二阶导致残差飙升、滞留或发散时：
   - 先用 **First-Order Upwind** 运行少量初始迭代（如 `50–200` 步，必要时配合稳健 `SIMPLE`），利用其更强的对角占优性建立基本流场趋势、抹平初期数值冲击；
   - 待流场与残差趋稳后，**必须切回 Second-Order Upwind**（动量、湍流、能量、组分等全部方程）继续迭代至最终收敛。
3. **硬红线**：**绝不能把一阶迎风结果作为最终工程解**。在多面体/四面体非结构网格、强旋流与组分混合等流动与网格斜交场景下，一阶迎风会引入严重数值耗散（false diffusion），人为高估混合并抹平梯度；一阶仅允许用于给二阶提供初场。

## 2. 截面均匀性与误差统计口径冻结（L4 后处理）

- **标准差自由度（`ddof`）**：计算截面速度/浓度相对标准偏差（`RSD` / `COV`）时，必须在报告与代码中显式声明并统一 `ddof=0`（总体标准差）或 `ddof=1`（样本标准差），禁止跨工况或对照文献时混用。
- **被平均物理量一致性**：截面平均流速、偏斜度与波峰因数计算前，必须显式锁定口径是**轴向速度分量**还是**速度幅值**，并区分**面积加权**与**质量流量加权**，严禁混口径对比。
- **诚实评级**：缺乏现场实测/实验幅值校准前，机械核验最高只记为 `EVIDENCE-COMPLETE`，不标 `Physical PASS`。

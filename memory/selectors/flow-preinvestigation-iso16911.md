---
id: omp-public/selectors/flow-preinvestigation-iso16911
aliases: [预调查, 测流方案, iso 16911, 测点选型]
flow_domain: internal
kind: selector
title: EN ISO 16911-2 管道流场预调查指标与测流方案决策树
stage: [L4, L5]
tags: [iso-16911, pre-investigation, reproducibility, skewness, crest-factor, flowmeter, selector]
summary: 基于 EN ISO 16911-2 的流场预调查三大指标（重复性 Rf、偏斜度 S、波峰因子 CF）公式、95% t 分布表及 Scheme 1–4 测点/声道安装方案决策树。
applies_to: [all]
---

# EN ISO 16911-2 管道流场预调查与测流方案决策树

> 依据：EN ISO 16911-2（Stationary source emissions — Manual and automatic determination of velocity and volume flow rate in ducts — Part 2: Automated measuring systems）。

## 1. 预调查采样布置前提

在待评估测量截面上，按等面积原则沿两条正交直径（主路径 Primary Path 与次路径 Secondary Path）提取各工况（如高负荷/低负荷）下的轴向速度剖面，并对每条路径上的测点速度进行无量纲归一化（除以对应截面平均速度）后，计算以下三项指标。

## 2. 三大定量预调查指标

### (1) 流场重复性 $R_f$（Reproducibility across loads/conditions）

衡量不同负荷或工况下无量纲速度剖面形态的相似程度：

$$R_f = t_{0.95(n-1)} \sqrt{\frac{\sum_{i=1}^{n}(x_{1i} - x_{2i})^2}{2n}}$$

- $x_{1i}, x_{2i}$：两种对比工况（如高/低负荷）在第 $i$ 个测点处的无量纲归一化速度；
- $n$：配对测点总数；
- $t_{0.95(n-1)}$：自由度为 $n - 1$ 的 **95% 置信水平双尾学生 $t$ 分布临界值**（常用值参考）：

| 自由度 $\nu = n - 1$ | 5 | 7 | 11 | 15 | 19 | 23 | 30 | $\infty$ |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| $t_{0.95(\nu)}$（双尾） | 2.571 | 2.365 | 2.201 | 2.131 | 2.093 | 2.069 | 2.042 | 1.960 |

### (2) 速度偏斜度 $S$（Skewness / Symmetry Ratio）

衡量单条直径左右两半侧速度分布的对称性（**注意：若有中心测点，计算 $S$ 时须剔除中心点**）：

$$S = \max\!\left(\frac{\bar{v}_{\text{half},1}}{\bar{v}_{\text{half},2}},\ \frac{\bar{v}_{\text{half},2}}{\bar{v}_{\text{half},1}}\right) \ge 1$$

其中 $\bar{v}_{\text{half},1}, \bar{v}_{\text{half},2}$ 分别为直径两侧等面积测点的平均轴向速度。$S = 1$ 表示完全对称。

### (3) 波峰因子 $CF$（Crest Factor）

衡量截面最大速度相对平均速度的尖锐/畸变程度：

$$CF = \frac{v_{\text{peak}}}{v_{\text{avg}}}$$

## 3. EN ISO 16911-2 测流方案决策树（Scheme 1–4）

按以下顺序逐级判定测量截面适合的在线测流仪表布置方案：

| 方案 | 判定条件 | 推荐测流仪表布置要求 |
| --- | --- | --- |
| **Scheme 1**（最理想） | $R_f \le 5\%$ **且** $CF \le 1.3$ **且** $S \le 1.2$ | 流场稳定、平缓且对称；可采用单点式（如单点皮托管/热式）或单声道线平均仪表。 |
| **Scheme 2** | $R_f \le 5\%$，但 $CF > 1.3$ **或** $S > 1.2$ | 速度剖面随负荷稳定但存在偏态或尖峰；优先采用沿主偏态方向的**单声道/多点线平均**仪表，必要时交叉双声道。 |
| **Scheme 3** | $R_f > 5\%$，且流场仍具一定规律性 | 速度分布随负荷变化明显；需采用**多声道超声波（交叉/多平面）或矩阵多点皮托管**，并覆盖多负荷标定。 |
| **Scheme 4**（最复杂） | 极强非对称/旋流（偏流角超限、严重回流或高 $R_f$） | 常规单平面仪表难以保证精度；须整改流道/加装整流装置、更换更优测点截面，或采用高精度多声道阵列并辅以 CFD/示踪气体现场标定。 |

> 审查提示：CFD 预调查给出的是定常雷诺平均流场下的 $R_f / S / CF$，报告中须同时注明是否已验证网格无关性及是否核查了偏流角（$\le 15^\circ$）。

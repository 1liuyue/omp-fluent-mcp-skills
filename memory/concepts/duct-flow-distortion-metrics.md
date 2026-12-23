---
id: omp-public/concepts/duct-flow-distortion-metrics
aliases: [烟囱, 烟道, 烟气管道, 烟气通道, 偏流角, 旋流角, 相对标准差, chimney, flue, stack flow]
flow_domain: internal
kind: concept
title: 管道/烟道流场畸变诊断指标与标准阈值（偏流角、RSD 与湍流度）
stage: [L1, L4, L5]
tags: [duct-flow, yaw-angle, swirl, rsd, turbulence-intensity, epa-method-1, epa-method-2, distortion]
summary: 定义管道/烟道流场畸变三大核心指标：偏流角/旋流角（US EPA Method 1/2/2F/2G <=15° 阈值）、速度/浓度相对标准偏差（RSD），并严格区分入口经验湍流度与流场内部局部湍流强度公式。
applies_to: [all]
---

# 管道/烟道流场畸变诊断指标与标准阈值

在评估弯头、变径、汇流、挡板等上游扰动对下游测量截面或设备性能的影响时，应同时定量提取以下三类无量纲诊断指标。

## 1. 偏流角 / 旋流角（Flow / Yaw Angle）

- **定义**：截面测点处的速度矢量 $\mathbf{v} = (v_x, v_y, v_z)$ 与管道轴向单位法向量 $\mathbf{n}_a$ 之间的夹角（以 $z$ 为轴向为例）：
  $$\theta = \arctan\!\left(\frac{\sqrt{v_x^2 + v_y^2}}{|v_z|}\right) \quad \text{或} \quad \theta = \arccos\!\left(\frac{\mathbf{v}\cdot \mathbf{n}_a}{\|\mathbf{v}\|}\right)$$
- **工程标准阈值（US EPA Method 1 / 2 / 2F / 2G & ISO 10780）**：
  - **无显著旋流判定**：测量截面所有测点偏流角的算术平均值 $\bar{\theta} \le 15^\circ$（部分规范同时关注是否存在局部回流 $v_a < 0$）。
  - **超标后果**：当 $\bar{\theta} > 15^\circ$ 时，常规 S 型皮托管或未校准单声道测速将产生显著系统误差，须采用 3D 球形/五孔探针（EPA Method 2F/2G）、加装整流器、移动测点位置，或改用多声道交叉声路抵消横向流速分量。

## 2. 速度 / 浓度相对标准偏差（RSD，Relative Standard Deviation）

用于量化截面上速度分布或示踪气体混合的均匀程度：
$$\mathrm{RSD} = \frac{\sigma}{\bar{x}} \times 100\% = \frac{\sqrt{\frac{1}{N-1}\sum_{i=1}^{N}(x_i - \bar{x})^2}}{\bar{x}} \times 100\%$$

- **应用场景**：
  - **速度均匀性评估**：对比不同轴向高度截面的速度 $\mathrm{RSD}$，判断上游弯头/汇流畸变衰减所需直管段长度（$L/D_h$）。
  - **示踪气体混合充分性评估**：比较不同下游截面的浓度 $\mathrm{RSD}$，通常要求达到充分混合区间（工程常以 $\mathrm{RSD} \le 5\%$ 或 $\le 2\%$ 为高置信度混合门槛，具体视标定精度等级而定）。
- **注意**：对非均匀网格面采样，应优先在面积权重或等面积代表点上计算 $\mathrm{RSD}$，避免因局部网格加密导致点样本统计偏置。

## 3. 湍流强度（Turbulence Intensity）——严禁混用两个公式

| 类型 | 公式 | 适用位置与工程含义 |
| --- | --- | --- |
| **充分发展光滑直管入口经验估算** | $$I_{\text{inlet}} = 0.16 \, Re_{D_h}^{-1/8}$$ | **仅用于 L3 入口边界条件预估**（缺乏实测湍流数据时估算入口 $k$ 与 $\varepsilon/\omega$）；不得拿来代表弯头/汇流下游的实际局部湍流度。 |
| **流场内部局部湍流强度** | $$I_{\text{local}} = \frac{u'}{U_{\text{ref}}} = \frac{\sqrt{\frac{2}{3}k}}{U_{\text{ref}}}$$ | **用于 L4 后处理诊断**（其中 $k$ 为 CFD 求解得到的局部湍动能，$U_{\text{ref}}$ 为局部平均速度或截面参考速度）；真实畸变流场内部 $I_{\text{local}}$ 常显著高于光滑直管经验值。 |

> 常见误区：在参数化多负荷算例中，若只修改入口速度而把 $I_{\text{inlet}}$ 写死为旧工况常数，会导致入口湍动能失真；建议在 Fluent 中将入口湍流度写为依赖入口 $Re_{D_h}$ 的命名表达式。

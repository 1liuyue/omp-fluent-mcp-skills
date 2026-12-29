---
id: omp-public/concepts/pressure-boundaries
kind: concept
title: 操作压力、表压、总压与压力出口回流
aliases: [操作压力, 工作压力, 绝对压力, 绝对压, 表压, 总压, 静压, 压力入口, 压力出口, 出口回流, 回流温度, 倒灌, 压力损失, 总压损失, 压降, operating pressure, pressure inlet, pressure outlet, gauge pressure, total pressure, pressure drop, reversed flow, backflow temperature]
stage: [L1, L3, L4]
tags: [operating-pressure, gauge-pressure, pressure-inlet, pressure-outlet, backflow]
summary: 先区分表压与绝压，再区分总压与静压。压力入口给总表压，普通亚声速压力出口给静表压。逐项核对回流总温、方向、湍流和组分，分开统计反向流入与净流量。
applies_to: [all]
---

# 压力边界应填哪个数

## 压力基准和压力种类是两个问题

同一压力种类、同一参考系且无另行扣除的静水头时，$p_{\rm abs}=p_{\rm op}+p_{\rm gauge}$。例如操作压力 101325 Pa、静表压 −500 Pa，绝对静压为 100825 Pa。负表压可以合理。气体状态方程需核对绝对静压和绝对温度。

| 条件 | 应核对的量 | 常见误判 |
| --- | --- | --- |
| `pressure-inlet` | 项目 `total_pressure` 对应 `Gauge Total Pressure`。能量方程下核对总温 | `Supersonic/Initial Gauge Pressure` 是超声速入口或初始化用的静表压。不能用静压测点直接代替总压 |
| 普通 `pressure-outlet`，局部亚声速流出 | `gauge_pressure` 对应出口静表压。平均压力或径向平衡选项另查分布定义 | 默认按局部法向速度判别。若局部超声速流出，该处压力由内部外推，指定背压不再直接施加 |
| 不可压、定密度、同一高度的局部比较 | $p_t-p_s=\rho U^2/2$，采用一致的速度参考系 | 可压缩流按状态方程和滞止关系换算。入口总压减出口静压包含出口动压，不能直接报总压损失 |

低马赫可压缩流的操作压力常取接近平均绝压，以减小舍入影响。高速可压缩流可在允许的路线下取 0 Pa 并一致输入绝压。Fluent 的 `incompressible-ideal-gas` 用操作压力算密度，需选代表性非零值。重力问题另查操作密度、高程及静水头扣除，避免重复叠加。换基准后应重新核对所有端口的物理绝压。

依据为 Fluent 2024 R2 [§8.14 操作压力](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_sec_op_press.html)、[§7.3 浮力与操作密度](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_bcs_sec_operating.html) 与 [§7.4.3、§7.4.9 压力边界](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_bcs_sec_bound_cond.html)。原生选项须另核对平台规格。

## 静压回升时能否仍有压力损失

可以。考虑等高、稳态、定密度、无轴功且进出口速度均匀的扩压段。取密度 1.2 kg/m³，入口和出口分别为 20、10 m/s，静表压分别为 0、120 Pa。按上式，总表压分别为 240、180 Pa。静压回升 120 Pa 的同时，总压损失为 60 Pa。若定义损失系数为总压损失除以入口动压，结果为 0.25。

实际剖面不均匀时应逐面求总压再按约定[截面加权](postprocessing-averaging.md)，不能直接用平均速度的平方代替速度平方的平均。记录参考截面、速度与权重。跨高程、风机或显著传热时另做能量分析。

## 出口出现 reversed flow

1. **先看流向和持续性**。统一向外为正，分面累计流出量与反向流入量的大小，净流出为两者之差。另列回流面积占比、位置、持续步数或物理时段。仅有净流量无法证明无回流，面数比例也不能代表流量比例。
2. **核对外界流入状态**。回流参数只在流入时生效，初始化阶段也可能用到。检查 `Backflow Pressure Specification` 的总压或静压处理、方向和参考系。按启用方程核对回流总温、[湍流参数](turbulence-intensity.md)、组分基准或次相体积分数。项目 `temperature_k` 在压力出口对应回流总温，`mass_fractions` 按组分名称闭合。查[回流组分键名](../pitfalls/PF-OUTLET-BACKFLOW-SPECIES.md)时不能把示例零值当成实际浓度。
3. **判断影响**。区分启动时短暂反向、出口截断回流泡和真实双向交换。若持续回流污染目标截面，检查外界压力与出口位置，按计划做延长出口或边界敏感性对比。`Prevent Reverse Flow` 会在相应面临时建立人工壁，改变边界行为，不能用来消除警告后直接验收。
4. **重新核算**[质量、组分与能量收支](convergence-and-conservation.md)。有反向输运时分清[净输运和单向流出平均](postprocessing-averaging.md)，按冻结条件判断，不能凭一条警告或全局残差给出物理结论。

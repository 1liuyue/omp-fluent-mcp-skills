---
id: omp-public/concepts/tracer-gas-dilution-method
aliases: [气体示踪, 示踪剂, 示踪气, 示踪物, 示踪气体, 施密特数, 稀释比, 浓度均匀性, 相对标准差, tracer gas, gas tracer, schmidt number]
medium: gas
flow_domain: internal
kind: concept
title: 示踪气体稀释法的流量反算与混合检查
stage: [L1, L3, L4]
tags: [tracer-gas, dilution, astm-e2029, iso-4053, species-transport, schmidt-number, calibration]
summary: 守恒式区分注入前与注入后流量。质量分数配质量流率，摩尔分数配摩尔流率或同基准气体体积流率。核查背景、干湿基、实际取样偏差、湍流施密特数及浓度 RSD。
applies_to: [all]
---

# 示踪气体稀释法的流量反算与混合检查

## 先选守恒基准

令 $F$ 为注入前主流流率，$q$ 为注入支流的总流率，$C_b$、$C_i$、$C_d$ 依次为上游背景、注入支流和下游混合流中的示踪组分分数。下游平均值按相应流率加权。

- 用质量分数时，流率均取质量流率。用摩尔分数时，流率均取摩尔流率。理想气体也可统一换算到同一参考温度、绝对压力和干湿基的体积流率。
- Fluent 输出质量分数 $Y_j$，仪器若读摩尔分数 $x_j$，用各组分摩尔质量 $M_j$ 换算。干基要剔除水蒸气并按干气重新归一化，相应主流和支流也统一到干基。

$$
x_j=\frac{Y_j/M_j}{\sum_k Y_k/M_k}
$$

## 分清注入前与注入后

稳态、无其他进出流或累积、示踪剂无生成和损失，且截面扩散通量可忽略时，有

$$
F C_b+q C_i=(F+q)C_d
$$

$$
F=q\frac{C_i-C_d}{C_d-C_b},\qquad
F+q=q\frac{C_i-C_b}{C_d-C_b}
$$

例如同基准下 $q=1$、$C_i=1$、$C_b=0$、$C_d=0.01$，注入前流率为 99，混合后为 100。不要把混合后流率当成主流流率。当下游与本底之差接近测量不确定度时，反算不稳定。检查背景漂移、仪器检出限与浓度单位，不能把 ppm 数字和分数直接相减。

## 判断测点能否代表混合流

1. 对照未注入工况，核查流量、压降、注入动量、密度差和浮力影响。筛选示踪剂时评估本底、反应、吸附、冷凝、检测干扰和现场限制。
2. [Fluent 非反应组分输运](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_th/flu_th_sec_volumetric.html)中，常用梯度扩散模型满足 $D_t=\nu_t/\mathrm{Sc}_t$。记录湍流施密特数、分子扩散系数和所用模型。可围绕选定值做敏感性分析，不能把一个经验值推广到全部模型。
3. 比较[流率加权平均](postprocessing-averaging.md)、实际采样方案估计值和[浓度 RSD](section-uniformity-rsd.md)。守恒式允许截面不均匀，但单点或少数测点替代混合值需要代表性证据。2% 或 5% 只能作为事先约定的示例目标。

方法范围见 [ASTM E2029](https://store.astm.org/e2029-25.html)。现场操作、校准和不确定度评定需核对实际采用的标准版本。

---
id: omp-public/concepts/thermal-wall-interface
kind: concept
title: 共轭传热的耦合壁、薄壁热阻与界面温跳
aliases: [共轭传热, 耦合壁, 界面温跳, 热接触, 接触热阻, 薄壁热阻, 壳传导, 壳导热, 热流密度, 热通量, 壁温, CHT, coupled wall, shell conduction, wall shadow, thermal contact resistance]
stage: [L1, L2, L3, L4]
tags: [cht, coupled-wall, thermal-contact, thermal-resistance, heat-flux]
summary: 选择显式固体、薄壁热阻或壳传导，核对 wall 与 shadow 的区域和温度取样位置。分别检查热流率闭合及接触热阻对应的温跳，区分 W、W/m²、K/W 与 m²·K/W。
applies_to: [all]
---

# 耦合壁两侧温度必须相等吗

理想接触要求同一界面位置的温度连续。有接触热阻且有热流时应预期温跳。即便是理想接触，邻近流体单元与固体单元的中心温度也可以不同。

## 先看热量经过哪些层

| 表示方式 | 能描述什么 | 核对要点 |
| --- | --- | --- |
| 显式固体区域与双侧 `Coupled` 壁 | 在固体网格内求温度分布，耦合壁从相邻区域解传热 | 对照 `wall`、`shadow`、相邻区域和覆盖面积。避免再给同一层叠加等效薄壁热阻或指定两侧固定温度 |
| 不启用 Shell Conduction 的薄壁 | 法向一维稳态导热，常导热系数时单位面积热阻为 $d/\lambda$ | 不能描述显著面内扩散或薄层蓄热。耦合壁的薄壁参数会赋给影子壁，勿重复累计 |
| Shell Conduction | 在法向之外还考虑面内导热，可分层描述 | 查每层厚度、材料、边缘连接和适用限制。有瞬态蓄热要求时另核对模型与时钟 |

按 Fluent 2024 R2 [User's Guide §7.4.15.5.7–8 及 Shell Conduction](https://ansyshelp.ansys.com/public/Views/Secured/corp/v242/en/flu_ug/flu_ug_bcs_sec_bound_cond.html)，对有厚度且未启用壳传导的壁，`Static Temperature` 为邻接单元温度，`Wall Temperature` 为邻域一侧表面温度，`Wall Temperature (Thin)` 为隔着薄层的另一面温度。先说明比较的是哪一面。

## 分别核对热流和温差

取 $Q_A,Q_B$ 为**流入各自区域为正**的热流率（W）。无独立热源、无储能、无侧向热量进出的接触面，应有 $Q_A+Q_B\approx0$。对均匀单位面积接触热阻 $R''$（m²·K/W）和共同面积 $A>0$，按同一覆盖范围比较面积平均温度，有

$$
q_{A\to B}''=-Q_A/A,\qquad
\overline T_A-\overline T_B=q_{A\to B}''R'',\qquad R_{\rm total}=R''/A.
$$

例如 $Q_A=-200$ W、$Q_B=200$ W、$A=0.1$ m²、$R''=0.002$ m²·K/W，热量从 A 到 B，热流密度为 2000 W/m²，A 侧高 4 K。热流闭合不保证测得的温跳正确。若热阻不均匀，先逐面计算热流密度与热阻的乘积再积分。若壁有热源或蓄热，按实际控制体补齐热收支。

## 项目复核

- v3 的 `thermal-contact` 需核对 `zone`、`shadow_zone`、两侧区域、完整覆盖及 `contact_resistance_m2_k_w`，理想接触显式写 0。它不传质。非共形面按共同覆盖积分，不按面序号直接相减。
- `regional_balance` 分别检查 `into_a_w`、`into_b_w` 之和及有双侧温度证据时的 `jump_a_minus_b_k`。温跳误差限取绝对限与相对限乘预测温跳绝对值中的较大者。缺少双侧数据时报告该项未核验，不能用邻近单元温度代填。
- [全域能量收支](convergence-and-conservation.md)中内部传热相互抵消。另验[流体近壁分辨率](yplus-wall-treatment.md)、固体厚度方向温度梯度和热点的局部加密敏感性。原生壳模型可用性与受控路线支持分别确认。

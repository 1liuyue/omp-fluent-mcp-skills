---
id: omp-public/concepts/no-field-data-credibility-standard
aliases: [网格无关性, 网格独立性, 网格敏感性, 不确定度, 可信度]
kind: concept
title: 无现场实测条件下 CFD 仿真可信度校核 14 项权威标准
stage: [L1, L4, L5]
tags: [vv, credibility, cas, gci, no-field-data, caveats, uncertainty, asme, nasa]
summary: 无目标设备现场实测数据时，按 5 阶段 14 项国际标准（ASME V&V 20/40、NASA-STD-7009B、AIAA G-077、ERCOFTAC、ITTC）建立可信度证据链；Validation 硬封顶 <= Level 2，须附显式局限声明。
applies_to: [all]
---

# 无现场实测条件下 CFD 仿真可信度校核 14 项权威标准

> **底线原则**：缺乏目标工程对象原位实测数据时，不能宣称模型已“绝对确认（Validated）”或单点绝对值完全等于现场读数；但可通过下列 **5 阶段 14 项标准证据链**，高置信度支撑主导流态结构、方案相对优劣排序与保守裕度预设计。

## 1. 五阶段 14 项校核总表

| 阶段 | 校核项 | 核心判据与要求 | 权威来源 |
| :--- | :--- | :--- | :--- |
| **总纲** | **01. 使用场景（COU）与风险分级** | 校核前冻结 Context of Use，按“模型影响权重 × 决策后果”定风险等级，证据深度与风险成正比。 | ASME V&V 40-2018 |
| **① 定解溯源** | **02. 输入谱系与概念模型确认** | 追溯几何、物性、初边值数据血统；核查 $Re, \mathrm{Ma}, \mathrm{Pr}$ 与简化假设，缺实测参数显式建档。 | NASA-STD-7009B (2024)；ERCOFTAC BPG (2000) |
| **② 数值验证** | **03. 网格质量与拓扑完整性** | 零负体积与非流形拓扑；通用基线最小正交质量 $> 0.1$、最大偏斜度 $< 0.95$，防棱柱层退化。 | Ansys Fluent/Meshing User's Guide；ERCOFTAC BPG |
| **② 数值验证** | **04. 近壁 $y^+/y^*$ 与壁面模型匹配** | 标准/非平衡壁面函数 $30 \le y^+ \le 300$（禁低于 $y^*=11.225$）；EWT/SST 精细分离与传热、SRS 须 $y^+ \approx 1$；粗糙壁面 $y_P > K_s$。 | Ansys Fluent Theory Guide；Launder & Spalding (1974) |
| **② 数值验证** | **05. 高阶离散与迭代误差解耦** | 二阶或更高阶离散（禁用一阶作终解）+ 双精度；残差降 3–4 个量级（强旋流 5–6 个量级，能量 $<10^{-6}$）且监测值渐近持平；网格研究中迭代误差须比离散误差小 2–3 个量级。 | ERCOFTAC BPG (2000)；ASME V&V 20-2009 (Sec. 2)；Fluent User's Guide |
| **② 数值验证** | **06. 控制体全局与分区守恒闭合** | 用高精度通量报告（`Flux Reports`，精度高于 `Surface Integration`）核算质量、动量与总焓平衡，净通量失衡率 $< 1\%$（高质量工程 $< 0.1\%\text{--}0.5\%$）。 | Ansys Fluent User's Guide；ERCOFTAC BPG (2000) |
| **② 数值验证** | **07. 空间离散误差量化（三网格 GCI）** | 至少 3 套相似加密网格（$r \ge 1.3$，推荐 $\sqrt{2}$ 或 $2$），求表观阶 $p$，按 $F_s=1.25$ 算 $\mathrm{GCI}_{\mathrm{fine}} = F_s |e_a|/(r^p-1)$，除以 $k=1.15$ 得标准数值不确定度 $u_{\mathrm{num}}$。 | ASME V&V 20-2009 (Sec. 2)；Celik et al. (2008)；ITTC 7.5-03-01-01 |
| **② 数值验证** | **08. 瞬态时间步、初场洗脱与平稳性** | 验证 $\Delta t$ 无关性；SRS（DES/SBES/SAS/LES）核心涡区 $\mathrm{CFL} \le 1$；先推进 2–5 倍流经时间 $t_{\mathrm{flow}}=L/U_0$ 洗脱初场，再采样 10–20 倍流经时间至统计收敛。 | F. Menter (ANSYS SRS Best Practice)；ITTC 7.5-03-01-01 |
| **③ 代理确认** | **09. 退化极限精确解析解校验** | 将复杂模型/UDF/多孔介质/源项退化至有精确解析解的极限工况（如层流圆管 $f_D=64/Re$、绝热总温守恒、严格对称流）核验实现无误。 | AIAA G-077-1998 (R2002)；Oberkampf & Roy (2010) |
| **③ 代理确认** | **10. 经典流体/传热关联式量级锚定** | 用 Darcy-Weisbach + Haaland/Colebrook、Idelchik 局部阻力、Gnielinski/Churchill-Chu 换热关联式核查数量级与单调趋势。 | ERCOFTAC BPG (2000)；Haaland / Idelchik / Gnielinski |
| **③ 代理确认** | **11. 积木式标模迁移确认（Building-Block）** | 在具同类主导流动特征且有公开权威实验（PIV/LDV）的标模上，用**一致网格拓扑、$y^+$ 带与离散格式**定量对标，再迁移至目标系统。 | AIAA G-077-1998 (R2002)；NASA-STD-7009B (2024) |
| **④ 交叉与 UQ** | **12. 多湍流模型、稳/瞬态与跨维互校** | 固定网格与离散格式，对比不同湍流封闭模型（如 SKE/RNG/RKE vs. SST $k\text{-}\omega$ vs. RSM）、定常 vs. 瞬态时均场及 3D vs. 1D 模型，量化 $u_{\mathrm{model}}$。 | NASA-STD-7009B (2024)；ERCOFTAC BPG (2000) |
| **④ 交叉与 UQ** | **13. 未知输入扰动传播与置信包络** | 对未知边界（入口畸变/旋流、壁面粗糙度 $K_s$、负荷波动、热阻）传播 $u_{\mathrm{input}}$，合成 $[Q_{\min}, Q_{\max}]$ 包络，检验工程结论与方案排序是否翻转。 | ASME V&V 20-2009 (Sec. 3)；NASA-STD-7009B (2024)；Oberkampf & Roy (2010) |
| **⑤ 赋信治理** | **14. 双维 CAS 评级与显式局限声明** | 独立评估 Capability 与 Results（Level 0–4）；**无目标实验数据时 Validation 硬封顶 $\le \text{Level } 2$**；报告须附 Explicit Caveats 界定适用域与数据缺口。 | NASA-STD-7009B & HDBK-7009B；ASME V&V 20-2009 (Sec. 1-2) |

## 2. 结论适用域边界（与平台裁决对齐）

- **可高置信采信**：主导流态空间分布规律、多方案相对优劣排序（全包络带 $[Q_{\min}, Q_{\max}]$ 内无结论翻转）、保守安全裕度预设计。
- **不可越界宣称**：无现场原位实测对标前，不可将纯仿真单点数值当作绝对计量定标值；平台机械门禁最高记为 `EVIDENCE-COMPLETE`，`Physical PASS` 须由人工带外签核。

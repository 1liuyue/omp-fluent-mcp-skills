---
id: omp-public/recipes/fluent-multi-load-parametric
kind: recipe
title: Ansys Fluent 2024 R2 多负荷与参数化设计点（Parametric Study）配方
stage: [L3, L4]
tags: [parametric, multi-load, design-point, fluent-24.2, initialization, write-data, recipe]
summary: 基于 Fluent 2024 R2 第 46 章规范的多负荷参数化设置配方：明确 3 种初始化模式、预建后处理面/报告、开启 Write Data 与 CFD-Pro 并发限制。
applies_to: [v242-sp0, all]
---

# Ansys Fluent 2024 R2 多负荷参数化设计点配方

> 依据：Ansys Fluent 2024 R2 User's Guide, Chapter 46 (*Performing Parametric Studies*, §46.6)。

以下说明 Fluent 原生设计点行为。受控研究按每点冻结输入、初始化来源、停止范围与输出核对实际支持。只读或仅规划时止于建议。共同基线不能扩大任务范围，每个点均须独立检查收敛和近壁分辨率。

## 1. 标准参数化建模原则

1. **基线算例冻结**：所有设计点（Design Points, DP）共用同一网格与基线算例（Base DP）。仅将真正变化的工况量注册为 `input_parameter=True`（如入口质量流量、入口速度、入口温度）；**基线中未注册为输入参数的隐性修改不得悄悄带入下一设计点**（Fluent 会强制要求新建研究或重置）。
2. **联动入口条件**。对各负荷核对[入口湍流强度](../concepts/turbulence-intensity.md)的来源。适用经验估算时随负荷重新计算，检查表达式使用的百分数与比例。
3. **预建所有后处理对象（关键红线）**：所有监测报告（Report Definitions）、输出参数（`output_parameter=True`）、截面（Planes/Isosurfaces）与采样线**必须在 Base DP 更新前创建完成**；Base DP 更新后才新建的后处理面不会自动同步到已有设计点（§46.6.8）。

## 2. 三种设计点初始化模式选型（§46.6.8.1）

更新设计点前必须显式指定初始化策略：

| 初始化选项 | Fluent 行为 | 适用场景 |
| --- | --- | --- |
| **`Case Settings`** | 按算例默认设置完全重新初始化（即使已有 data 也会 reset） | 各工况差异大，或要求各点不沿用先前的解。 |
| **`Base Data`** | 读入 Base DP 的 `.dat.h5`，套用新输入参数后继续热启动迭代 | 各点从同一已核验的基准场热启动；单独检查基准场适用性。 |
| **`Previous Updated`** | 顺序更新时用上一个已更新设计点的 data 初始化下一个设计点（启用后无论 `Write Data` 是否勾选均会写 data） | 连续单调参数扫描（如逐步增大流量或攻角）以平滑过渡。 |

> 热启动（`Base Data` / `Previous Updated`）可能使[全局缩放连续性残差](../concepts/continuity-residual-scaling.md)的分母偏小。逐点核对残差口径、工程监控量稳定性与适用的质量、能量守恒，不能跨设计点拼接稳定窗口。

## 3. 高频踩坑避险清单

1. **新建设计点默认不保存 `.dat.h5`**：Fluent 设计点表新建 DP 时 `Write Data` 默认为 **Off**。如需保留各负荷流场以便离线后处理或对比组图，必须逐点显式开启 `Write Data = On`。
2. **`Read Case Before Each Design Point Update`**：默认 `Yes`，确保每个设计点从干净基线读入。
3. **许可证并发限制**：`CFD-Pro` 许可证**不支持并发更新多个设计点**，必须按顺序逐个更新；仅具备相应 HPC/并发求解许可时才启用并发更新。
4. **独立归档与 Run DAG 结合**：每个负荷收敛后应独立落盘结果摘要与版本，严禁覆盖上一负荷的求解摘要。

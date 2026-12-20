---
id: omp-public/concepts/yplus-wall-treatment
kind: concept
title: 壁面 y+ 核验标准与壁面处理映射
stage: [L2, L3, L4]
tags: [yplus, boundary-layer, turbulence, wall-treatment, audit]
summary: 壁面 y+ 必须按互斥区间（<=1、1-5、5-30 缓冲层、30-300 对数律、>300 过粗）统计，并与所选湍流模型壁面处理一致。
applies_to: [all]
---

# 壁面 $y^+$ 核验标准

## 1. 互斥分段定义（与 `omp_platform.physics.audit_yplus` 对齐）

| 分段 | 区间 | 物理含义 |
| --- | --- | --- |
| `resolved_le_1` | $y^+ \le 1$ | 粘性底层充分解析（低雷诺数/SST $k$-$\omega$ 推荐） |
| `viscous_sublayer_1_to_5` | $1 < y^+ \le 5$ | 粘性底层上缘（可接受过渡区） |
| `buffer_5_to_30` | $5 < y^+ < 30$ | 缓冲层（标准壁面函数应尽量规避） |
| `log_law_30_to_300` | $30 \le y^+ \le 300$ | 对数律区（标准/可扩展壁面函数目标区） |
| `too_coarse_gt_300` | $y^+ > 300$ | 首层过粗，壁面剪切与传热失真 |

## 2. 达标判据

- **低雷诺数解析（`low_re`，如 SST $k$-$\omega$ 精确阻力/换热）**：中位数 $y^+ \le 1$ 且 P95 $y^+ \le 5$。
- **壁面函数（`wall_function`，如 Realizable $k$-$\varepsilon$ + SWF）**：缓冲层占比 $\le 15\%$ 且 $>300$ 占比 $\le 5\%$。
- **$y^+$ 不敏感处理（`yplus_insensitive`，如 Fluent SST/EWT）**：缓冲层占比 $\le 25\%$ 且 $>300$ 占比 $\le 5\%$。
- 任意负值或 `NaN`/`Inf` 直接判 `FAIL`；无有效数据时诚实判 `UNKNOWN`。

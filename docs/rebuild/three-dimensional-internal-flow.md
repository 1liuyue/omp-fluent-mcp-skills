# 三维内流准备与回放

`scripts/prepare_internal_flow.py` 在新的项目目录生成可审计的 Fluent ASCII 混合网格、输入清单和 v2 快照。它只准备 Run。正式计算由现有 `mesh-check`、`cfd_transaction` 预览和具有对应 solve 权限的 worker 完成。准备器不发权限，不启动 Fluent。

管网系统加密时，在 `passage` 中显式指定整数 `rim_segments`（24 至 4096），并随面网格一起加密。每个端口的周长除以分段数须小于或等于目标最大尺寸。每档独立准备并运行原生检查，再用 `scripts/assess_internal_flow.py` 的 `--grid-receipts` 选项同时核对三档。网格检查、时间分辨率和实验精度分别判定，详见[第八阶段复审](phase8-reliability-review.md)。

## 输入约定

调用者确认 STEP 表达流体本身、所有管口数及出口共用的表压。STEP 需由单一封闭无空腔实体组成，允许任意平移和旋转。圆端盖必须为单环平面，邻接圆柱，采用真实单位。入口靠 SI 坐标锚定，不依赖 CAD 编号与顺序。同位候选、入口复用、管口数不一致均会阻断。若存在盲端、侧向开孔、分割端盖、非圆管或多种出口条件，先另行确认边界，不能把未分类壁面自动当成出口。此处不从机械装配体抽取负体积。

以下 JSON 是独立的配置示例。坐标、速度、物性和预算须按当前问题给定。外部网格已在准备阶段生成，声明 `source.kind=mesh`、三维及 SI，`inputs/reference/discretization.json` 记录单元类型、层厚、生成版本和 STEP 哈希。Fluent 直接导入时保留棱柱和四面体。

```json
{
  "passage": {
    "kind": "network",
    "ports": {
      "input_unit": "mm",
      "inlets": [
        {"center_m": [0.0, 0.018, 0.0], "speed_m_s": 1.0},
        {"center_m": [0.0, -0.018, 0.0], "speed_m_s": 1.2}
      ],
      "outlets": {"gauge_pressure_Pa": 0.0}
    },
    "outlet_count": 2,
    "tolerance_m": 0.000001,
    "layers": 10,
    "growth": 1.25,
    "size_ratio": 0.2
  },
  "density_kg_m3": 998.2,
  "viscosity_pa_s": 0.001003,
  "intensity": 0.05,
  "viscosity_ratio": 10.0,
  "courant_number": 20.0,
  "residual_limit": 0.001,
  "iterations": 800,
  "first_height_m": 0.000012,
  "target_p95": 0.85,
  "max_refinements": 3,
  "max_cells": 200000,
  "resources": {"max_cores": 1, "max_ram_gb": 4.0, "max_wall_seconds": 1500, "min_free_disk_gb": 1.0}
}
```

可选 `courant_number` 固定 Coupled 求解的流动 Courant 数。未填时沿用 Fluent 当前值，在实际回执中核对。`coupling` 默认 `Coupled`，可选 `SIMPLE`。选用 SIMPLE 时删除 `courant_number`，可用 `relaxation` 指定 `pressure`、`mom`、`k`、`omega` 等已激活的因子。Coupled 使用 `explicit_pressure` 和 `explicit_momentum`。所有调整只用于新 Run，须保留首次未收敛的记录。

`size_ratio` 是最大表面尺寸与最小管口直径之比。棱柱层总厚度按几何级数计算，限制在最小口径的 5% 以内，同时检查共面管口间隙。这个保守检查不能证明任意 CAD 内部无碰撞。生成后继续检查雅可比、连通性和 Fluent 原生网格质量，定位壁面厚度突变后必须重新划网。小 y⁺ 本身不能保证棱柱层覆盖整个边界层。

圆管使用轴向扫掠、分级六面体环及棱柱中心，轴向为 +X。把 `passage` 换成下列对象，省去 `--step`。压力截面需位于管内且严格递增，至少三处，选取充分发展段。面积按实际离散截面计算，Darcy 系数用名义直径，需另报圆周离散误差。

```json
{
  "kind": "duct", "diameter_m": 0.04, "length_m": 4.0, "rings": 24,
  "sectors": 24, "step_m": 0.04, "taps_m": [2.4, 2.8, 3.2, 3.6],
  "speed_m_s": 1.0, "gauge_pressure_pa": 0.0
}
```

## 命令

```powershell
python scripts/prepare_internal_flow.py config.json projects/new-network --step domain.step
python scripts/prepare_internal_flow.py config.json projects/refined-network --step domain.step --parent projects/new-network/runs/new-network
python scripts/assess_internal_flow.py projects/refined-network/runs/refined-network
```

第二行需先按现有流程求解父 Run。准备器要求配置和 STEP 字节与父级一致，读取绑定的 CFF 壁面数据，按目标与实测 p95 比值缩小首层，每次最小倍率 0.5。仅当父级验收证据完整、首层确需调整且有剩余次数时才派生子项目。新 Run 仍须独立通过原生检查和受控事务。评估命令会核对已完成作业、快照、事务、重读回执、各口方向、守恒、截面几何与壁面单元类型。默认近壁验收要求中位数与 p95 均不超过 1。单次命令不会自动替用户签发物理结论。

## 盲测参考

先由保管人对输入、带随机盐的答案文件和方法做独立登记。评估器先仅给出预测与 `prediction_sha256`。把预测另行封存后再释放答案，沿用原 Run 顺序，追加 `--reference answer.json --reference-sha256 <已登记答案哈希> --prediction-sha256 <已登记预测哈希>`。几何答案含 `volume_m3`、可选 `salt_hex` 和 `ports[]`。每个端口含 `role`（inlet 或 outlet）、`center_m`、`area_m2` 和 `outward_unit_normal`。摩阻实验答案含 `source` 与 `cases[]`，每点需有 `re_D`、`darcy_f`、`reported_experimental_error_pct`。拒绝缺点、重用测点、非唯一 Re 匹配或近壁未达标的结果。工程容差、实验误差和压力拟合线性分别报告。哈希能检出改动，不能单独证明保管人与开发者独立。

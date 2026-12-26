# PyFluent 06 · 排气歧管容错网格与流动（Exhaust System FTM）

- **所属分类**：基础流场、传热与混合（[返回 Demo 总目录](../../README.md)）
- **官方来源**：[Fault-tolerant meshing workflow using settings objects](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/exhaust_system_settings_api.html)
- **官方输入**：`examples.download_file("exhaust_system.fmd", "pyfluent/exhaust_system")`
- **OMP 规格**：[1:1 官方 L2 FTM + L3 求解规格 `spec.json`](spec.json) · [官方基准 `reference.json`](reference.json) · [实机对照数据 `live_comparison.json`](live_comparison.json) · [提示词 `prompt.md`](prompt.md)

## 四核监控续算

`p1-sp0-06-05` 读取第 550 次已提交的成对检查点，保留原 255,481 单元、三入口、SST 和二阶离散。Coupled 关闭伪时间，流动 Courant 数为 1，内部 AMG 终止阈值为 0.001。续算 80 次后连续三批满足残差、质量和三组压降稳定性要求，连续性残差为 `3.032e-4`，末批三组压降分别为 14.1731、14.1696 和 14.1694 Pa。重载后质量相对误差为 `2.26e-5`，整案达到 `EVIDENCE-COMPLETE`。下文的 100 和 200 次截面图保留原始出处。

## 物理与 L2 声明式 FTM 参数（1:1 对齐官方）

- **L2 容错网格（`Fault-tolerant Meshing`，内嵌于 `spec.json` `mesh` 节点）**：
  - 封盖边界：`inlet-1`, `inlet-2`, `inlet-3`, `outlet-1`；区域识别：`fluid-region-1`（流体域）、`void-region-1`（空腔）
  - 漏孔阈值：`leakage-1`（X 向，`6.4 mm`）；自动过滤 `origin-*` 死区，体网格填充与 `ftm-dirty-geometry` 门禁验收
- **L3 求解配置**：
  - 3D 稳态等温 `SST k-ω`，介质 `air`；三入口 `inlet-1/2/3` 均为 `1.0 m/s` 法向速度入口；出口 `outlet-1` 为 `0 Pa` 压力出口（回流湍流度 `5%`）
  - 官方对照截面：`x = 0.38 m` 中截面速度云图

## Ansys Fluent 24.2 SP0 实机验收与官方 1:1 对照（真实 255k FTM 体网格）

本案例已完成两轮实机闭环验证：
1. **平台内 L2 声明式 FTM → L3 求解全自动闭环（`p3-ftm-l2-02`，总耗时 `4m 03s`）**：直接输入官方脏几何 `exhaust_system.fmd`，经 OMP L2 `mesh-build` Saga 事务（`tx-03bc85d4`）原生执行 17 步 `Fault-tolerant Meshing` 工作流生成 **255,481 单元** SI 米制体网格（`min_orthogonal_quality = 0.0791 >= 0.05`、`max_skewness = 0.9200 <= 0.96`、`ftm-dirty-geometry` 门禁 **`EVIDENCE-COMPLETE`**），随后同 Run 自动消费 L2 网格收据完成 **100 步** L3 求解（`tx-5534947f`，与官方 100 步一致），`x = 0.38 m` 截面最大速度 **`5.3975 m/s`**（对比官方 `5.38 m/s` 偏差 **`+0.32%`**），质量守恒误差 **`3.33e-5`**（**`flux_audit = EVIDENCE-COMPLETE`**）。
2. **200 步长程求解与发表级后处理图件（`pyfluent-e87475ec0302`）**：在同源 255,481 单元 FTM 体网格上完成 200 步复核（2 核，耗时 `170.0 s`，峰值内存 `1.48 GB`）。

| 核验项 | OMP 100 步 L2→L3 全闭环 | OMP 200 步长程复核 | PyFluent 官方基准（`exhaust_system_017.png`） | 对比结论 |
| --- | --- | --- | --- | --- |
| 网格来源与单元数 | L2 Saga `tx-03bc85d4`（`255,481`） | 同源 FTM（`255,481`） | `exhaust_system.fmd` FTM | 逐单元一致 |
| `x = 0.38 m` 截面最大速度（单元原值） | **`5.3975 m/s`**（切片 `5.3851`） | **`5.3670 m/s`**（节点 `5.2914`） | **`5.38 m/s`** | **`+0.32%` / `-0.24%`**（高度一致） |
| 质量守恒相对误差（3 入口 vs 出口） | **`3.33e-5`** | **`5.17e-5`** | 官方脚本未核验通量 | 均达 `flux_audit = EVIDENCE-COMPLETE` |
| 三支管至出口压降（`inlet-1/2/3 → outlet-1`） | `14.124` / `14.119` / `14.127 Pa` | `14.137` / `14.131` / `14.131 Pa` | 几何对称 | 三支管一致性 `< 0.06%` |

![排气歧管 x = 0.38 m 中截面速度云图（100 步 L2→L3 全闭环 vs 200 步长程复核，共用 viridis 0–6 m/s 色标）](assets/x038_velocity_contour.png)

![三支管与集气腔多截面流速分布与定位图](assets/geometry_locator_sections.png)

![排气歧管壁面 y+ 分布与区间占比](assets/boundary_layer_yplus_panel.png)

## 快速运行

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py demo/run_pyfluent_demos.py --offline
& $py demo/run_pyfluent_demos.py --download 06-exhaust-system-ftm
& $py demo/run_pyfluent_demos.py --prepare 06-exhaust-system-ftm
```

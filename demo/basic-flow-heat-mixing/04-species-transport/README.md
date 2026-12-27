# PyFluent 04 · 组分输运与 2D 轴对称甲烷-空气燃烧（Species Transport）

[SP0 毫米网格与体积温度独立复测](../../../docs/rebuild/phase1-generality-review.md)使用相同物理设置，新增三项温度报告。第 360 次迭代联合收敛，新进程重载后体积平均温度为 1088.065 K。

- **所属分类**：基础流场、传热与混合（[返回 Demo 总目录](../../README.md)）
- **官方来源**：[Modeling Species Transport and Gaseous Combustion](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/species_transport.html)
- **官方输入**：`examples.download_file("gascomb.msh.gz", "pyfluent/tutorials/species_transport")`（原始单位 mm，经 `scale_factor = 0.001` 缩放到 SI 米）
- **OMP 规格**：[1:1 官方燃烧规格 `spec.json`](spec.json) · [实机对照数据 `live_comparison.json`](live_comparison.json) · [提示词 `prompt.md`](prompt.md)

## 物理配置（1:1 对齐官方）

- **求解器与化学反应**：2D `axisymmetric` 稳态、`pressure-based`、`k-epsilon-realizable`（自动终段二阶迎风）、`energy = true`、`reactions = "eddy-dissipation"`、Fluent 内置数据库混合物 `methane-air`（`incompressible-ideal-gas`，5 组分 `ch4/o2/co2/h2o/n2`）。
- **边界条件**：
  - `velocity-inlet-8`（空气入口）：`0.5 m/s`，`300 K`，湍流度 `10%`，`D_h = 0.44 m`，`o2 = 0.23, n2 = 0.77`
  - `velocity-inlet-6`（燃料喷口）：`80.0 m/s`，`300 K`，湍流度 `10%`，`D_h = 0.01 m`，`ch4 = 1.0`
  - `pressure-outlet-9`（压力出口）：`0 Pa`，回流 `300 K`，`o2 = 0.23, n2 = 0.77`
  - `wall-7`（恒温外壁 `300 K`）、`wall-2`（绝热喷嘴壁）、`symmetry-5`（`symmetry → axis` 自动转换并还原区域名）

## Ansys Fluent 24.2 SP0 实机验收结果（`p3-gascomb-02`）

2 核 / **`340` 步达到 `decision = "converged"`**（全部 10 方程残差达标，冷重载复核通过，**`flux_audit = EVIDENCE-COMPLETE`**）：

| 核验项 | OMP Fluent 24.2 SP0 实测值 | PyFluent 官方基准 | 对比结论 |
| --- | --- | --- | --- |
| 火焰峰值静温（单元原值） | **`2303.95 K`** | **`~2300 K`** | **`+0.17%`**（高度一致） |
| 出口质量加权温度 | **`1846.37 K`** | **`~1840 K`** | **`+0.35%`**（高度一致） |
| 出口面积加权速度 | **`3.318 m/s`** | **`~3.37 m/s`** | **`-1.54%`**（OMP 强制二阶迎风） |
| 质量守恒相对误差 | **`1.19e-6`** | `< 2e-3` | `flux_audit = EVIDENCE-COMPLETE` |
| 总焓守恒闭合误差 | `+0.58 W / 28,311 W`（`0.002%`） | — | 化学放热与壁面散热精确闭合 |
| 出口组分质量分数（`ch4 / o2 / co2 / h2o / n2`） | `0.00049 / 0.0540 / 0.1143 / 0.0936 / 0.7375` | 出口组分构成 | 质量和 `= 1.000000` |

**原图勘误**　图 (c) 中的 “99.95% Burned” 不能由出口甲烷质量分数推出。0.000488 表示出口混合物中甲烷的质量分数。计算甲烷转化率需要进出口甲烷质量流率，并处理回流和其他源项。图中负半径是镜像显示，积分只取原始轴对称域。

![官方 gascomb.msh.gz 2D 轴对称甲烷-空气燃烧温度与 CO2/CH4 组分云图](assets/gascomb_flame_temperature_species.png)

## 快速运行

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py demo/run_pyfluent_demos.py --offline
& $py demo/run_pyfluent_demos.py --download 04-species-transport
& $py demo/run_pyfluent_demos.py --prepare 04-species-transport
```

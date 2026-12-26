# PyFluent 02 · 翅片管流固共轭传热（Conjugate Heat Transfer）

- **所属分类**：基础流场、传热与混合（[返回 Demo 总目录](../../README.md)）
- **官方来源**：[Conjugate Heat Transfer](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/conjugate_heat_transfer.html)
- **官方输入**：`examples.download_file("cht_fin_htc_new.scdoc", "pyfluent/examples/CHT")`（Linux/macOS 使用 `.scdoc.pmdb`）
- **OMP 规格**：[L2 周期建网规格 `mesh_spec.json`](mesh_spec.json) · [L3 14 区求解规格 `spec.json`](spec.json) · [实机对照数据 `live_comparison.json`](live_comparison.json) · [提示词 `prompt.md`](prompt.md)

## 四核监控复测

`p1-sp0-02-01` 使用原 452,614 单元的 L2 文件重新初始化。七项工程量、进出口流量、各方程残差及热平衡在第 250、300 次连续两批达标，末窗跨度 150 次。末批平均压降 401.09 Pa，出口温度 316.09 K。重载复核后整案达到 `EVIDENCE-COMPLETE`。下文保留原 250 次运行的图件与对照结果。

## 物理与多区域周期性耦合（1:1 对齐官方）

- **材料**：
  - `air`（流体）：$\rho = 1.2\ \mathrm{kg/m^3}$，$\mu = 1.5\times 10^{-5}\ \mathrm{Pa\cdot s}$，$k = 0.026\ \mathrm{W/(m\cdot K)}$，$c_p = 1006\ \mathrm{J/(kg\cdot K)}$
  - `aluminum`（翅片固体）：$\rho = 2719\ \mathrm{kg/m^3}$，$k = 200\ \mathrm{W/(m\cdot K)}$，$c_p = 871\ \mathrm{J/(kg\cdot K)}$
  - `copper`（双铜管固体）：$\rho = 8978\ \mathrm{kg/m^3}$，$k = 340\ \mathrm{W/(m\cdot K)}$，$c_p = 381\ \mathrm{J/(kg\cdot K)}$
- **14 区域 + 9 对展向平移周期面 + 5 组共形流固热接触 + 35 个非共形网格接口**：
  - 7 个流体区（`fluid-in`、`fluid-out`、`fluid-sweep-fin`、`fluid-tet-1..4`）、5 个铝翅片区（`solid-sweep-fin`、`solid-tet-1..4`）、2 个铜管区（`solid-tube-1..2`）；
  - 9 对展向平移周期边界（精确节距 $\Delta z = -2.3\ \mathrm{mm}$）经严格类型化 `PeriodicRecoveryStep` 在 L2 自动恢复，并在 L3 经 `periodic_pairs` 双向 `shadowZoneId` 与冷重载回读核验；
  - `inlet`（`4.0 m/s`, `293.15 K`）、`outlet`（`0 Pa`, `293.15 K`）、双铜管内壁对流边界 `wall-inner-tube-1/2`（$h = 1050\ \mathrm{W/(m^2\cdot K)}$，$T_\infty = 353.15\ \mathrm{K}$）。

## Ansys Fluent 24.2 SP0 实机验收结果（1:1 官方 L2→L3 全闭环）

- **L2 声明式周期性 Watertight 建网（`cht-official-l2-01 / tx-be886861`）**：由官方 `cht_fin_htc_new.scdoc` 自动生成 **`452,614`** 纯多面体单元（耗时 `321.1 s`，峰值内存 `1.76 GB`），精确恢复 9 对平移周期面（`z-translation = -2.300000e-03 m`）、35 个非共形网格接口与固-固内面剖分，`min_orthogonal_quality = 0.07270 >= 0.05`、`max_skewness = 0.92730 <= 0.96`，离线复核 `audit_mesh_receipt = EVIDENCE-COMPLETE`。
- **L3 14 区周期性 CHT 求解（`cht-official-l3-01 / tx-4f84a195`）**：2 核 / **`250` 步**（对齐官方步数，全部 5 方程残差达标、9/9 监控量全部 `stable = true`、零病态告警），冷重载复核与 **`audit_run_flux = EVIDENCE-COMPLETE`**。

| 核验项 | OMP Fluent 24.2 SP0 实测值 | 守恒 / 物理基准 |
| --- | --- | --- |
| 终段残差（`continuity / u,v,w / energy`） | `1.91e-4` / `3.6e-7~1.1e-6` / `5.67e-10` | 全部方程 `< 1e-3` / `< 1e-6`（`residual_failures = {}`） |
| 质量守恒相对误差（`inlet` vs `outlet`） | **`1.57e-6`** | `< 2e-3`（通过） |
| 全局能量守恒相对误差 | **`3.14e-5`**（净失衡 `1.57e-4 W` / `5.606 W`） | `< 1e-2`（空气焓升与双铜管总换热量吻合至 `0.003%`） |
| 5 组共形流固热接触误差与温跃 | 热失衡 `2.29e-9 ~ 4.76e-8`；温跃 `<= 5.68e-14 K` | CFF `SV_T` / `SV_HEAT_FLUX` 独立复核全通过 |
| 压降 `avg_pressure_drop` / 出口均温 `outlet_temp` | **`401.09 Pa`** / **`316.09 K`**（`+22.94 K`） | 稳定窗口漂移 `0.19 Pa` / `0.012 K` |
| 百叶窗段峰值速度 `max_vel_louvers4` | **`17.03 m/s`** | 入口 `4.0 m/s` 经百叶窗通道加速 |
| 双铜管换热量 / 峰值温度（Tube 1 / Tube 2） | **`3.131 W` (`320.18 K`)** / **`2.474 W` (`326.77 K`)** | 上游管温差大换热量更高，总换热量 **`5.606 W`** |

![官方 cht_fin_htc_new.scdoc 14 区域周期性百叶窗翅片管：z = 2.45 mm 翅片温度、z = 3.05 mm 流道速度与沿程体平均压降/温升](assets/cht_official_louvered_fin.png)

## 快速运行

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py demo/run_pyfluent_demos.py --offline
& $py demo/run_pyfluent_demos.py --download 02-conjugate-heat-transfer
& $py demo/run_pyfluent_demos.py --prepare 02-conjugate-heat-transfer
```

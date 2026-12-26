# PyFluent 05 · 催化转化器多孔介质流动（Catalytic Converter）

- **所属分类**：基础流场、传热与混合（[返回 Demo 总目录](../../README.md)）
- **官方来源**：[Modeling Flow Through Porous Media - Catalytic Converter](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/catalytic_converter_workflow.html)
- **官方输入**：`examples.download_file("catalytic_converter.dsco", "/pyfluent/catalytic_converter/")`（Linux/macOS 使用 `.dsco.pmdb`）
- **OMP 规格**：[L2 多区建网规格 `mesh_spec.json`](mesh_spec.json) · [L3 五区多孔求解规格 `spec.json`](spec.json) · [实机对照数据 `live_comparison.json`](live_comparison.json) · [提示词 `prompt.md`](prompt.md)

## 四核监控续算

`p1-sp0-05-04` 从第 750 次的成对终解续算，保留原 348,824 个单元、五区拓扑、多孔阻力、材料、边界和二阶格式。Fluent 读取后核验物理设置，并重载已配置的 case/data，未重新初始化。Coupled 关闭伪时间，流动 Courant 数为 1，内部 AMG 终止阈值为 0.001。第 950 和 1000 次连续两批通过，末窗跨度为 150 次。

末批压降 73.377 kPa，出口平均温度 800.00 K。终解重载后的质量相对误差为 `8.48e-8`，全局能量相对误差为 `8.48e-8`，整案达到 `EVIDENCE-COMPLETE`。下文保留初次运行的对照结果。

## 物理与多孔介质参数（1:1 对齐官方）

- **介质**：Fluent 内置 `nitrogen`（$\rho = 1.138\ \mathrm{kg/m^3}$，$\mu = 1.663\times 10^{-5}\ \mathrm{Pa\cdot s}$，$c_p = 1040.67\ \mathrm{J/(kg\cdot K)}$，$k = 0.0242\ \mathrm{W/(m\cdot K)}$）
- **双多孔蜂窝载体（`fluid:substrate:2`、`fluid:substrate:1`，启用 `laminar_zone = true`）**：
  - 粘性阻力 `viscous_resistance_1_m2 = [1.0e6, 1.0e6, 1.0e3]`（高横向阻力强制蜂窝整流）
  - 惯性阻力 `inertial_resistance_1_m = [1.0e3, 1.0e3, 1.0e3]`
- **边界与五区串联拓扑**：`inlet`（`125.0 m/s`, `800.0 K`, `D_h = 0.5 m`, `k-epsilon-realizable` 终段二阶迎风）、`outlet`（`0 Pa`, `800.0 K`, `D_h = 0.5 m`）、21 个绝热外壳与传感器壁面；`fluid:0` → `fluid:substrate:2` → `fluid:3` → `fluid:substrate:1` → `fluid:1` 经 4 个共形 `fluid-continuity` 内部流面串联耦合。

## Ansys Fluent 24.2 SP0 实机验收结果（1:1 官方 L2→L3 全闭环）

- **L2 声明式 Watertight 建网（`cat-cad-l2-02 / tx-5996f439`）**：由官方 `catalytic_converter.dsco` 自动生成 **`348,824`** 纯多面体单元（16 个非计算外壳实体在 `Update Regions` 置 `dead`），`min_orthogonal_quality = 0.1479 >= 0.05`，`max_skewness = 0.8521 <= 0.96`，`max_aspect_ratio = 78.34`，离线复核 `audit_mesh_receipt = EVIDENCE-COMPLETE`。
- **L3 五区多孔求解（`cat-official-l3-02 / tx-24fcfa6d`）**：2 核 / **`150` 步**（对齐官方步数，终段二阶迎风，零回流异常），冷重载复核与 **`audit_run_flux = EVIDENCE-COMPLETE`**。

| 核验项 | OMP Fluent 24.2 SP0 实测值 | 守恒 / 物理基准 |
| --- | --- | --- |
| 总压降 `converter_pressure_drop`（`inlet − outlet`） | **`73,555.8 Pa`**（`73.56 kPa`） | 双载体阶梯压降各约 `~31.5 / 31.2 kPa` |
| 质量流量（`inlet` / `outlet`） | `+0.278464` / `-0.278467 kg/s` | 全局相对误差 **`8.45e-6`**（`< 2e-3`） |
| 5 个分区独立质量/能量误差 | `1.12e-6 ~ 3.14e-5` | 全部 5 区独立闭合（`balanced = true`） |
| 出口均温 / 能量残差 | **`799.9999995 K`** / **`4.81e-12`** | 全局能量相对误差 **`8.45e-6`** |
| 官方 5 轴向截面质量加权速度（`z = 0.375 / 0.330 / 0.280 / 0.230 / 0.185 m`） | `62.20 / 25.82 / 24.42 / 25.82 / 26.69 m/s` | 载体截面理论表观速度 `25.86 m/s`（误差 `0.15%`），整流均匀度 `> 0.99` |
| 官方 5 轴向截面平均静压（`z = 0.375 → 0.185 m`） | `75.05 → 57.68 → 43.53 → 28.40 → 12.33 kPa` | 双多孔砖线性 Darcy-Forchheimer 降压 |

![官方 catalytic_converter.dsco 中截面静压与流速分布及 5 轴向截面实测值](assets/catalytic_converter_official_flow.png)

## 快速运行

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py demo/run_pyfluent_demos.py --offline
& $py demo/run_pyfluent_demos.py --download 05-catalytic-converter
& $py demo/run_pyfluent_demos.py --prepare 05-catalytic-converter
```

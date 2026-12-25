# PyFluent 01 · Mixing Elbow 湍流混合与传热（实机已验收）

- **所属分类**：基础流场、传热与混合（[返回 Demo 总目录](../../README.md)）
- **官方来源**：[Fluent setup and solution using settings objects](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/mixing_elbow_settings_api.html)
- **官方输入**：`examples.download_file("mixing_elbow.msh.h5", "pyfluent/mixing_elbow")`（`17,822` 单元，`sha256: 0e449d74...`）
- **OMP 架构**：`SimulationSpec v2`（`solve` 路由）· [规格文件](spec.json) · [官方基准](reference.json) · [实机对照数据](live_comparison.json)

---

## 一、物理与边界条件（对齐官方真实网格）

- **介质**：`water-liquid`（$\rho = 998.2\ \mathrm{kg/m^3}$，$\mu = 1.003\times 10^{-3}\ \mathrm{Pa\cdot s}$，$c_p = 4182\ \mathrm{J/(kg\cdot K)}$，$k = 0.6\ \mathrm{W/(m\cdot K)}$）
- **区域**：`elbow-fluid`
- **模型**：3D 稳态、`pressure-based`、`SST k-ω`、开启能量方程
- **边界**：
  - `cold-inlet`（`velocity-inlet`）：`0.4 m/s`，`293.15 K`，湍流度 `5%`
  - `hot-inlet`（`velocity-inlet`）：`1.2 m/s`，`313.15 K`，湍流度 `5%`
  - `outlet`（`pressure-outlet`）：`0 Pa`，回流湍流度 `5%`，粘性比 `4`
  - `symmetry-xyplane`（`symmetry`）、`wall-elbow` 与 `wall-inlet`（绝热壁面）

---

## 二、Fluent 24.2 SP0 实机结果 vs PyFluent 官方对照

在 Windows 本机 Ansys Fluent 24.2 SP0（3ddp，2 核）经带外 `--require-tty` 授权执行，第 **120 步**（耗时 `54.4 s`）满足全方程残差 + 守恒 + 50 步稳定窗口连续 3 批通过并自动交付：

| 对照指标 | OMP Fluent 实机实测 | PyFluent 官方 / 理论基准 | 偏差与结论 |
| --- | --- | --- | --- |
| **对称面最高速度**（`symmetry-xyplane`） | **`1.3820 m/s`** | 官方 `mixing_elbow_016.png`：**`1.38 m/s`** | **`+0.15%`** · 吻合 |
| **出口质量加权温度** | **`296.2298 K`** | 绝热混合理论值：**`296.2297 K`** | **`+0.0001 K`** · 吻合 |
| **质量守恒相对误差** | **`1.19 × 10⁻⁷`** | 冻结限值 `1.0 × 10⁻³` | 达标（远优于限值） |
| **能量守恒误差** | 绝对 **`0.0413 W`** / 相对 **`8.27 × 10⁻⁶`** | 冻结限值 `1.0 W` / `5.0 × 10⁻³` | 达标 |
| **独立复算裁决（`flux_audit`）** | **`EVIDENCE-COMPLETE`** | 机械最高裁决 | **通过** |

---

## 三、OMP 自动交付图件（实机终解）

![Mixing Elbow 三维截面定位与沿程面积平均速度](assets/geometry_locator_sections.png)

![Mixing Elbow 壁面 y+ 分布与区间占比统计](assets/boundary_layer_yplus_panel.png)

> **工程透明提示**：`boundary_layer_yplus_panel.png` 如实揭示官方教学网格 `mixing_elbow.msh.h5` 的壁面 $y^+$ 主体落在 `[5, 30)` 过渡层；工程精算需进一步加密近壁边界层，而非仅凭残差收敛下结论。

---

## 四、一键复现命令

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py demo/run_pyfluent_demos.py --offline
& $py demo/run_pyfluent_demos.py --download 01-mixing-elbow
& $py demo/run_pyfluent_demos.py --prepare 01-mixing-elbow
```

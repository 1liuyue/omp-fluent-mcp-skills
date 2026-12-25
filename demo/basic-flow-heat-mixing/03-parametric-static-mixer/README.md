# PyFluent 03 · 静态混合器参数研究（实机双设计点已验收）

- **所属分类**：基础流场、传热与混合（[返回 Demo 总目录](../../README.md)）
- **官方来源**：[Parametric study workflow](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/parametric_static_mixer_1.html)
- **官方输入**：`examples.download_file("Static_Mixer_main.cas.h5", "pyfluent/static_mixer")`（`22,771` 单元，`sha256: 717e1f40...`）
- **OMP 架构**：`SimulationSpec v2` + `Study v1` · [规格文件](spec.json) · [显式设计点计划](study_plan.json) · [Sobol 采样计划](sampling_plan.json) · [官方基准](reference.json) · [实机对照数据](live_comparison.json)

---

## 一、参数研究设计点（对齐官方 `DP_table_012.png`）

- **区域与介质**：流体区 `fluid`，介质 `air`（$\rho = 1.225\ \mathrm{kg/m^3}$，$c_p = 1006.43\ \mathrm{J/(kg\cdot K)}$），`SST k-ω` + 能量方程，200 步监控策略 v3
- **边界**：双入口 `inlet1`、`inlet2`，出口 `outlet`，绝热壁面 `wall`
- **扫描设计点**：
  - **`Base DP`**：`inlet1: 0.5 m/s @ 300 K`，`inlet2: 1.0 m/s @ 350 K`
  - **`DP1`**：`inlet1: 1.0 m/s @ 500 K`，`inlet2: 1.0 m/s @ 350 K`

---

## 二、Fluent 24.2 SP0 实机双设计点 vs PyFluent 官方对照

两个设计点均在 Windows 本机 Ansys Fluent 24.2 SP0（3ddp，2 核）经独立 `--require-tty` 授权完成求解，全部 7 个方程残差达标且稳定窗口连续 3 批通过，`flux_audit` 均为 **`EVIDENCE-COMPLETE`**：

| 设计点 | 指标 | OMP Fluent 实机实测 | PyFluent 官方 `DP_table_012.png` | 偏差与结论 |
| --- | --- | --- | --- | --- |
| **`Base DP`**<br>（150 步收敛，87.5 s） | 出口面积加权平均温度 `outlet-temp-avg` | **`333.3759 K`**（质量加权 **`333.3334 K`**） | **`333.3... K`**（绝热理论 `333.3333 K`） | **`+0.013%`**（质量加权 `+0.0001 K`）· 吻合 |
| | 出口面积加权平均速度 `outlet-vel-avg` | **`1.512176 m/s`** | **`1.506855 m/s`** | **`+0.35%`** · 吻合 |
| | 质量 / 能量守恒 | `1.80 × 10⁻⁶` / `5.56 × 10⁻¹¹` | 限值 `1e-3` / `5e-3` | **`EVIDENCE-COMPLETE`** |
| **`DP1`**<br>（190 步收敛，96.9 s） | 出口面积加权平均温度 `outlet-temp-avg` | **`425.0052 K`**（质量加权 **`425.0000 K`**） | **`425.004 K`**（绝热理论 `425.0000 K`） | **`+0.0003%`**（偏差 `0.0012 K`）· 吻合 |
| | 出口面积加权平均速度 `outlet-vel-avg` | **`2.034557 m/s`** | **`2.029791 m/s`** | **`+0.23%`** · 吻合 |
| | 质量 / 能量守恒 | `3.44 × 10⁻⁶` / `8.69 × 10⁻¹⁰` | 限值 `1e-3` / `5e-3` | **`EVIDENCE-COMPLETE`** |

---

## 三、OMP 自动交付图件（`Base DP` 非对称进气 vs `DP1` 对称进气）

### `Base DP`（`0.5 m/s` vs `1.0 m/s`）截面定位与壁面 $y^+$（100% $y^+ < 1$）

![Static Mixer Base DP 截面定位与速度分布](assets/base_dp_sections.png)

![Static Mixer Base DP 壁面 y+ 分布](assets/base_dp_yplus.png)

### `DP1`（`1.0 m/s @ 500 K` vs `1.0 m/s @ 350 K`）对称高速进气截面定位

![Static Mixer DP1 截面定位与对称速度分布](assets/dp1_hot_sections.png)

---

## 四、一键复现命令

```powershell
$py = '.\.venv\Scripts\python.exe'
& $py demo/run_pyfluent_demos.py --offline
& $py demo/run_pyfluent_demos.py --download 03-parametric-static-mixer
& $py demo/run_pyfluent_demos.py --prepare 03-parametric-static-mixer
```

# PyFluent 08 · 可压缩跨声速外流（External Compressible Flow / NACA 0012）

- **所属分类**：外气动、可压缩流与瞬态（[返回 Demo 总目录](../../README.md)）
- **参考官方页面**：[Modeling External Compressible Flow](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/external_compressible_flow.html)
- **OMP 规格**：[PBNS + SST 规格 `spec.json`](spec.json) · [DBNS + SA + FMG 规格 `spec_dbns_sa_fmg.json`](spec_dbns_sa_fmg.json) · [实机对照数据 `live_comparison.json`](live_comparison.json) · [提示词 `prompt.md`](prompt.md)

> **诚实说明**：官方示例目录中的 `wing.scdoc / wing.pmdb` 为 2019 年旧版 SpaceClaim 530（ACIS 29.0）格式，在本机 Windows Fluent 24.2 SP0 CAD 读取器下触发 `CAR: invalid argument` 导入回滚。为在不造假的前提下 100% 实机验证 **Wave 2 全部可压缩外流能力**，本目录使用平台内置 Gmsh + `write_fluent` 生成的 **28,812 单元 2D NACA 0012 跨声速翼型网格**（AGARD AR-138 Test Case 01，$M_\infty = 0.80, \alpha = 1.25^\circ$），在同一不可变网格上完成 **PBNS+SST** 与 **DBNS+SA+FMG** 双求解路线实机验证。

## 四核监控续算

`p1-sp0-08-13` 沿用二维 PBNS + SST 的网格、气体模型、边界和二阶格式，从第 1148 次续算至第 1228 次。Coupled 关闭伪时间，流动 Courant 数取 10000，压力和动量显式松弛均为 0.25，$k$ 和 $\omega$ 松弛均为 0.5，耦合方程 AMG 内部终止阈值取 `1e-5`。这一组数值只在当前网格和续算起点上验证。

每 10 次采样，末窗跨度 50 次。远场净流量、温度、升阻力系数、各方程残差与守恒连续三批达标。末窗净流量极差为 `4.63e-7 kg/s`，绝对容差 `1e-6 kg/s`，相对容差 0.001。重载后 $C_d=0.024780$、$C_l=0.255111$，质量相对误差 `1.33e-9`，能量差 0.1112 W。80 个远场面的 CFF 积分与报告相差 `7.19e-13 kg/s`。整案达到 `EVIDENCE-COMPLETE`。原始 Wave 2 数据、图件及密度基失败记录见下文。

## 物理与 Wave 2 通用内核能力

- **可压缩理想气体 + 三系数 Sutherland 黏度律**：`density_law: "ideal-gas"` + `viscosity_law: "sutherland"`（$\mu_0 = 1.716\times 10^{-5}\ \mathrm{Pa\cdot s}, T_0 = 273.11\ \mathrm{K}, S = 110.56\ \mathrm{K}$）。
- **单外包 `pressure-far-field` 远场边界与远场守恒审计**：支持 `mach_number` + `angle_of_attack_deg` 自动转单位方向向量；远场质量守恒按自由来流参考通量 $\rho_\infty U_\infty A_{\mathrm{ref}}$ 归一化，彻底消除单远场边界误判。
- **双求解器与双湍流路线**：同一平台内核零源码修改支持 `pressure-based + Coupled + sst-k-omega` 与 `density-based-implicit + Roe-FDS + Courant=5.0 + spalart-allmaras + fmg`（自动钉死 `nut` 二阶迎风并路由 SP0 `turbulent_viscosity_ratio_profile.value`）。
- **通用壁面 $C_p(x/c)$ 提取**：通过 [aerodynamics.py](../../../src/omp_platform/post/aerodynamics.py) 直接从原始 CFF `SV_P` 提取上下翼面压力系数与激波位置。

## Ansys Fluent 24.2 SP0 实机验收结果（$M_\infty = 0.80, \alpha = 1.25^\circ$）

| 求解路线（同一 28,812 单元网格，300 步） | $C_d$ | $C_l$ | 上翼面激波 $x/c$ | 远场质量相对误差 | 重载复验 | 审计裁决 |
| --- | --- | --- | --- | --- | --- | --- |
| **PBNS Coupled + SST $k\text{-}\omega$ + Sutherland** | **`0.02478`** | **`0.2551`** | **`0.580`**（$M_{\max}=1.355$） | **`1.36e-7`** | `reloaded = true` | **`EVIDENCE-COMPLETE`** |
| **DBNS Implicit (Roe-FDS, CFL=5) + SA + FMG + Sutherland** | `0.02814` | `0.2737` | `0.596` | `3.60e-2`（300 步 CFL=5 远场波未完全洗出） | `reloaded = true` | `FAIL`（诚实检出未收敛） |

- **基准对照**：AGARD AR-138 湍流 NACA 0012（$M_\infty = 0.80, \alpha = 1.25^\circ$）文献范围 $C_d \approx 0.022\text{–}0.026$、$C_l \approx 0.25\text{–}0.33$，上翼面正激波位于 $x/c \approx 0.57\text{–}0.62$；PBNS+SST 驻点峰值 $C_{p,\max} = +1.146$，与 $M_\infty = 0.80$ 可压缩等熵驻点理论值 $+1.170$ 高度吻合。

![NACA 0012 跨声速马赫数云图（含 M=1.0 声速线）与 PBNS/DBNS 表面 Cp(x/c) 激波对比（600 dpi）](assets/transonic_naca0012_shock_cp.png)

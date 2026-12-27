# PyFluent 07 · Ahmed 车体外气动仿真（Ahmed Body External Aerodynamics）

- **所属分类**：外气动、可压缩流与瞬态（[返回 Demo 总目录](../../README.md)）
- **官方来源**：[Ahmed Body External Aerodynamics Simulation](https://fluent.docs.pyansys.com/version/stable/examples/00-fluent/ahmed_body_workflow.html)
- **官方输入**：`examples.download_file("ahmed_body_20_0degree_boi_half.scdoc", "pyfluent/examples/Ahmed-Body-Simulation")`（Linux/macOS 使用 `.scdoc.pmdb`）
- **OMP 规格**：[L2 Watertight 建网规格 `mesh_spec.json`](mesh_spec.json) · [L3 外气动求解规格 `spec.json`](spec.json) · [实机对照数据 `live_comparison.json`](live_comparison.json) · [提示词 `prompt.md`](prompt.md)

## 四核监控续算

从原第 150 次的 case/data 续算，`p1-sp0-07-01` 在第 350 次停止。升阻力系数、压差、流量、残差和质量守恒连续三批达标，末窗跨度 125 次。冷重载后 $C_d=0.28520$、$C_l=0.25435$，质量相对误差为 `5.04e-10`，整案达到 `EVIDENCE-COMPLETE`。见[运行索引](../../live-runs.json)。下文和原图记录 Wave 1 终解，保留原判定。

## 物理与 Wave 1 通用内核能力

- **介质与模型**：空气（$\rho = 1.225\ \mathrm{kg/m^3}$，$\mu = 1.7894\times 10^{-5}\ \mathrm{Pa\cdot s}$），`k-epsilon-realizable` 稳态外流（`Coupled`），自由来流 $U_\infty = 30.0\ \mathrm{m/s}$（官方半模几何中 `inlet` 位于 $z = +2.088\ \mathrm{m}$、`outlet` 位于 $z = -2.088\ \mathrm{m}$，主流沿 $-Z$）。
- **冻结多壁面对象选择器（`entity_groups`）**：通过通配符 `name_pattern: "wall_ahmed_body_*"` 在预检期冻结并哈希锁定 `["wall_ahmed_body_front", "wall_ahmed_body_main", "wall_ahmed_body_rear"]` 三壁面组合。
- **冻结参考量与统一气动系数测量（`reference_values` + `measurements`）**：冻结半模迎风投影面积 $A_{\mathrm{ref}} = 0.05601601\ \mathrm{m^2}$、$\rho_\infty = 1.225\ \mathrm{kg/m^3}$、$U_\infty = 30.0\ \mathrm{m/s}$、$L = 1.044\ \mathrm{m}$，统一驱动 Fluent 24.2 SP0 `report_definitions.drag / lift`（`report_output_type`）写入、冷重载回读与求值。
- **开放外流移动地面（`shared_boundaries.py`）**：`wall_ground` 采用正交 `wall_motion: "moving"` + `wall_velocity_m_s: [0, 0, -30.0]`（同向移动路面）；另通过独立 15 步探针验证了 `shear_condition: "specified-shear"`（`shear_stress_pa: [0, 0, 0]`）在 SP0 下的写入/回读/重载闭环。

## Ansys Fluent 24.2 SP0 实机验收结果（1:1 官方 L2→L3 全闭环）

- **L2 声明式 Watertight 建网（`tx-f2e9f43b`）**：由官方 `.scdoc` 自动生成 **`254,029`** `poly-hexcore` 单元（含前/中/尾局部面加密、尾流 BOI 加密、表面质量优化 0.4 及 8 层边界层），`min_orthogonal_quality = 0.1669 >= 0.05`，`max_skewness = 0.8331 <= 0.96`，`max_aspect_ratio = 25.18`，`mesh_audit = EVIDENCE-COMPLETE`。
- **历史 L3 外气动求解（150 步用满预算，冷重载复验，仅通量通过）**：`reloaded = true`，`flux_audit = EVIDENCE-COMPLETE`。

| 核验项 | OMP Fluent 24.2 SP0 实测值 | 守恒 / 物理基准 |
| --- | --- | --- |
| 车身三壁面阻力系数 `cd_ahmed` | **`0.2852`** | Ahmed & Ramm (1984) 20° 斜背基准 $C_d \approx 0.25\text{–}0.285$ |
| 车身三壁面升力系数 `cl_ahmed` | **`0.2550`** | 20° 后背强下洗与正升力特征一致 |
| 半模气动阻力 `drag_force_n` | **`8.8059 N`** | $F_D / (\tfrac12\rho U_\infty^2 A_{\mathrm{ref}}) = 0.28517584$（8 位有效数字精确自洽） |
| 质量守恒相对误差 `mass_balance_rel_err` | **`4.90e-8`** | `< 1e-3`（`EVIDENCE-COMPLETE`） |
| 对称面邻元（$x = 0$ 面）原始速度极值 | `0.16 ~ 48.02 m/s` | 速度模显示低速尾迹，回流需另看有符号轴向速度 |
| 对称面邻元（$x = 0$ 面）原始压力系数 $C_p$ | `-1.733 ~ +1.037` | 前鼻驻点 $C_p \approx +1.0$、前倒角与斜背肩部负压吸力峰清晰 |

![官方 Ahmed Body 20° 半模对称面速度模与压力系数 Cp 实机复核图（600 dpi）](assets/ahmed_body_official_wake.png)

> **原图勘误**　网格的 `symmetry_centerplane` 共 6,085 个边界面，全部位于 x = 0。上表取这些面相邻单元的原始值。图中 x = 0.002 m 只能表示偏置切片，不能标作对称面。原图保留供追溯，压力系数的色标仅覆盖 −1 至 1，两端三角表示越界值。来流沿 −z，速度模不能区分正向和反向。该历史计算的连续性残差为 0.0016767，勿与后续监控复测混用。

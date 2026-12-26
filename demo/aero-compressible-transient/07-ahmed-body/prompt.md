请基于 Ansys PyFluent 官方 Ahmed Body 20° 斜背半模算例（`ahmed_body_20_0degree_boi_half.scdoc`），在 OMP Fluent 平台下完成 L2 Watertight Geometry 网格生成与 L3 外气动稳态求解：

1. **L2 建网**：导入官方 `.scdoc`，对 `wall_ahmed_body_front`（10 mm）、`wall_ahmed_body_rear`（6 mm）、`wall_ahmed_body_main`（15 mm）及尾流 BOI（25 mm）施加局部加密，表面网格质量优化至 0.4，生成 8 层边界层与 `poly-hexcore` 体网格并通过原生质检。
2. **L3 外气动求解**：空气（$\rho=1.225\ \mathrm{kg/m^3}$，$\mu=1.7894\times 10^{-5}\ \mathrm{Pa\cdot s}$），`k-epsilon-realizable`、`Coupled`，入口来流 $30\ \mathrm{m/s}$（沿 $-Z$），同向移动地面 `[0, 0, -30] m/s`。
3. **冻结对象组与气动系数**：通过 `entity_groups` 冻结 `wall_ahmed_body_*` 三壁面组合，冻结半模迎风参考面积 $A_{\mathrm{ref}}=0.05601601\ \mathrm{m^2}$、来流密度与速度，配置 `cd_ahmed`、`cl_ahmed`、`drag_force_n` 报告并完成冷重载验证、质量守恒审计及对称面速度/压力系数复核图。

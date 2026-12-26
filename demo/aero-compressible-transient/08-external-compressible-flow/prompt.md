请基于可压缩外流基准（2D NACA 0012 跨声速翼型，$M_\infty = 0.80, \alpha = 1.25^\circ$，对应 AGARD AR-138 Test Case 01 / PyFluent External Compressible Flow 物理体系），在 OMP Fluent 平台下完成以下仿真与对比验证：

1. **物理与物性**：开启能量方程与可压缩理想气体（`density_law="ideal-gas"`，$p_{\mathrm{op}} = 101325\ \mathrm{Pa}$），采用三系数 `sutherland` 黏度律（$\mu_0 = 1.716\times 10^{-5}\ \mathrm{Pa\cdot s}, T_0 = 273.11\ \mathrm{K}, S = 110.56\ \mathrm{K}$）。
2. **远场与对象组**：单外包 `pressure-far-field` 边界（$M_\infty = 0.80, \alpha = 1.25^\circ, T_\infty = 288.15\ \mathrm{K}$）；通过 `entity_groups` 冻结 `airfoil_*` 上下翼面，配置 `reference_values` 及 `cd_airfoil` / `cl_airfoil` 报告。
3. **双求解路线验证**：分别运行 `pressure-based + Coupled + sst-k-omega`（`spec.json`）与 `density-based-implicit + Roe-FDS + Courant=5.0 + spalart-allmaras + fmg`（`spec_dbns_sa_fmg.json`），核验远场参考质量通量守恒与上下翼面激波 $C_p(x/c)$ 分布。

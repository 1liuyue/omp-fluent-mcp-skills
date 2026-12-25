请按 OMP Fluent `RegionalSpec v3` 规范演练「基础流场、传热与混合」官方案例 `05-catalytic-converter`：
1. L2 声明式多区域建网（`demo/basic-flow-heat-mixing/05-catalytic-converter/mesh_spec.json`）：基于官方 `catalytic_converter.dsco` 执行 Watertight 建网，将 16 个非计算外壳实体置 `dead`，生成 5 个连续流体/多孔载体计算域并通过质量门禁。
2. L3 五区串联多孔求解（`demo/basic-flow-heat-mixing/05-catalytic-converter/spec.json`）：冻结高温氮气（`125 m/s @ 800 K`）、4 个共形 `fluid-continuity` 内部流面与双各向异性 Darcy-Forchheimer 多孔层流载体（`laminar_zone = true`），先执行 `cfd_transaction(dry_run=True)` 预览并提出带外 `--require-tty` 审批。
3. 求解完成后执行 `flux_audit` 逐区核验 5 区质量/能量守恒，并汇报总压降及官方 5 轴向截面质量加权流速。

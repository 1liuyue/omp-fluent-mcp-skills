请按 OMP Fluent `RegionalSpec v3` 规范演练「基础流场、传热与混合」官方案例 `02-conjugate-heat-transfer`：
1. L2 声明式周期建网（`demo/basic-flow-heat-mixing/02-conjugate-heat-transfer/mesh_spec.json`）：基于官方 `cht_fin_htc_new.scdoc` 执行 Watertight 多面体建网，自动恢复 9 对展向平移周期面（$\Delta z = -2.3\ \mathrm{mm}$）、35 个非共形网格接口与固-固内面剖分，并通过网格质量硬门禁。
2. L3 多区域周期性 CHT 求解（`demo/basic-flow-heat-mixing/02-conjugate-heat-transfer/spec.json`）：冻结 14 区域（空气/铝百叶窗翅片/双铜管）、5 组共形流固热接触与双铜管内壁对流边界（`h = 1050 W/(m²·K) @ 353.15 K`），先执行 `cfd_transaction(dry_run=True)` 预览并提出带外 `--require-tty` 审批。
3. 求解完成后执行 `flux_audit` 独立核验质量平衡、全局能量闭合及 5 组共形热接触温跃，汇报压降、出口均温与双管换热量。

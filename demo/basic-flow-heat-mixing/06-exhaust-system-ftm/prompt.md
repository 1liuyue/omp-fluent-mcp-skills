请按 OMP Fluent L0–L5 规范演练「基础流场、传热与混合」官方案例 `06-exhaust-system-ftm`（`demo/basic-flow-heat-mixing/06-exhaust-system-ftm/spec.json`）：
1. 冻结官方脏几何 `exhaust_system.fmd` 的 `mesh_then_solve` 规格（L2 17 步声明式 `Fault-tolerant Meshing`，封盖 `inlet-1/2/3` 与 `outlet-1`、6.4 mm 漏孔阈值、自动过滤 `origin-*` 死区并按 `ftm-dirty-geometry` 验收体网格）。
2. 在 L2 网格收据验收通过后，同 Run 自动衔接 L3 三入口（`1.0 m/s`）等温 `SST k-ω` 求解；每次写操作均先执行 `cfd_transaction(dry_run=True)` 预览并提出带外 `--require-tty` 审批。
3. 求解完成后执行 `flux_audit` 核验三入口至出口质量平衡，并对照官方 `x = 0.38 m` 截面峰值速度基准（`5.38 m/s`）。

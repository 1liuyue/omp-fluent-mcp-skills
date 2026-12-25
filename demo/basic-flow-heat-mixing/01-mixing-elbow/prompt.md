请按 OMP Fluent L0–L5 规范演练「基础流场、传热与混合」官方案例 `01-mixing-elbow`（`demo/basic-flow-heat-mixing/01-mixing-elbow/spec.json`）：
1. 体检环境并冻结混合弯管规格（官方 `mixing_elbow.msh.h5`，冷入口 `0.4 m/s @ 293.15 K`、热入口 `1.2 m/s @ 313.15 K`、水介质 `water-liquid`、`SST k-ω` + 能量方程）。
2. 在 L3 先做 `cfd_transaction(dry_run=True)` 预览，输出带外 `--require-tty` 审批命令，等待人类操作员批准后再提交。
3. 求解完成后执行 `flux_audit` 核验质量与能量守恒，并按 `geometry_locator_sections` 与 `boundary_layer_yplus_panel` 出图和 `figure_audit`。

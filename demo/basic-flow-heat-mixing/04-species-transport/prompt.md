请按 OMP Fluent L0–L5 规范演练「基础流场、传热与混合」官方案例 `04-species-transport`（`demo/basic-flow-heat-mixing/04-species-transport/spec.json`）：
1. 冻结官方 `gascomb.msh.gz`（`mm → m` 经 `scale_factor = 0.001` 缩放）2D 轴对称 `eddy-dissipation` 甲烷-空气体积燃烧规格（`k-epsilon-realizable` 终段二阶迎风、`methane-air` 五组分、`symmetry-5 → axis` 自动转换与区名还原）。
2. 确认空气/燃料入口与 `pressure-outlet-9` 回流组分质量分数归一，先执行 `cfd_transaction(dry_run=True)` 预览并提出带外 `--require-tty` 授权提案。
3. 求解完成后执行 `flux_audit` 独立核验质量守恒与总焓闭合，对照官方火焰峰值温度（`~2300 K`）与出口温度（`~1840 K`）。

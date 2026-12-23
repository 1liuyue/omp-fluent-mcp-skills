# 仿真证据报告与安全交付（`references/report.md`）

1. **生成离线报告**：切至 `L5 (deliver)`，调用 `report_build(run_dir=...)` 从 SQLite `state.db` 投影输出 `result/report.md`（带 `<!-- omp:auto:*:start/end -->` 自动同步标记）并登记产物哈希。
2. **报告同步与哈希核对**：交付前执行 `omp-fluent build-report <run_dir> --check`（底层调用 `check_report_sync` + `audit_report_figure_hashes`），确认自动同步块无漂移且报告中的图件 SHA-256 前缀与 `figure_manifest.json` 一致。
3. **显式局限声明（Explicit Caveats）**：缺乏目标设备现场实测数据时，报告必须显式披露适用域边界（仅支撑流态诊断、相对方案排序与保守裕度预设计，不替代现场绝对定标）及未实测假设参数。
4. **门禁与签核分离**：调用 `approve_gate(run_dir=..., gate_id=..., verdict="EVIDENCE-COMPLETE", reason=...)` 仅推进机械完备性；`Physical PASS` 必须交由人工带外 CLI 签发。
5. **安全清理中间检查点**：先调用 `cleanup_run(run_dir=..., dry_run=True)` 预览，再在有效带外授权下执行清理；系统实时重算 `solve/final/` 哈希且永不删除终产与 `.evidence/state.db*`。

有已确认的记忆取舍时按[声明格式](memory-flywheel.md)交付。复核 `omp:auto:memory` 区段，核对卡片来源、版本、取舍和候选，发生内容漂移时从台账重建。手工编辑报告不会更新台账。

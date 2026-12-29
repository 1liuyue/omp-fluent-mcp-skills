# 踩坑候选隔离区

这里是独立任务可用的隔离区，不是各项目的汇总库。项目绑定的 Run 只使用原项目的 `memory/candidates/`。候选（`kind: candidate`、`quarantined: true`）不进入有效卡目录、检索、覆盖或采纳记录，隔离目录不打入发行包。

- 只有 MCP `report_build` 在交付条件满足时才可能自动提取恢复证据。原始候选、台账和回执留在原项目，不要移到这里。`distill_pitfall` 用于显式蒸馏，不能把自动回执改作手工来源。
- 发布前核查脱敏、复现条件、验证结果和适用范围，由人工具名复核。模拟证据不可晋级。`--reviewer` 记录复核者姓名，不验证身份，也不授予执行权限或物理签核资格。
- 用 `omp-fluent memory promote-pitfall` 单独晋级。自动候选必须加 `--run-dir` 指向原始 Run 对账；缺失、错配、内容变更或证据不全时保持隔离。普通手工候选无需此参数。成功后默认移除候选，`--keep-candidate` 可保留隔离副本，不可换号重复发布。

[查看证据条件与完整命令](../../docs/memory/how-to-use-memory.md#候选隔离与晋级)

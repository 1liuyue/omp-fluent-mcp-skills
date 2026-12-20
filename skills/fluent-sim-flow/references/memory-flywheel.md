# 渐进记忆召回与 Pitfall Replay Flywheel（`references/memory-flywheel.md`）

1. **按需三级召回**：进入新阶段时先调 `memory_query(mode="l1", stage="L2"|"L3"|...)` 拉取 Top-K 精简摘要，再仅对相关卡片调 `memory_query(mode="l2", card_id=...)`。
2. **报错免疫召回**：遇到 Fluent/PyFluent 报错时立即调 `memory_query(mode="pitfalls", error_text=...)` 精准命中 Top 1–2 条免疫卡。
3. **踩坑蒸馏与隔离**：当一次事务经历「报错 → 回滚 → 调整后成功」时，在 `L5` 调用 `distill_pitfall(...)` 将脱敏微坑位卡写入隔离区 `memory/candidates/`；人工复核后用 `omp-fluent memory promote-pitfall` 晋级为正式规范卡。

# 参数化研究与 Run DAG 分支（`references/parametric.md`）

1. **Run DAG 分叉**：从同一已验证基线运行通过 `omp-fluent init-run --project-dir <proj> --from-parent <base_run> --decision "..."` 派生子分支，自动记录 `parent_run_id` 与父检查点实时 SHA-256。
2. **路径防漂移**：遵循 `PF-PARAM-CWD-DRIFT`，所有导出设计表与归档路径一律使用绝对路径。
3. **跨分支统一对比**：所有子分支共享统一 `project.json` 基准（或显式记录差异），后处理统一色标范围（`shared_range=True`）输出对比图。

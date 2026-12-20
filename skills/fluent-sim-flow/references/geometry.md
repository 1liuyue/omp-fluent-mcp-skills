# 几何检查与预处理（`references/geometry.md`）

1. **源输入只读**：`projects/<slug>/inputs/geometry/` 全程只读，严禁原地修改 STEP 文件。
2. **前置审计**：调用 `geometry_audit(step_path=...)` 核查 ISO-10303-21 头、长度单位（`m`/`mm`/`inch`/`unknown`）、实体数量与非 ASCII 字符（`PF-MESH-NONASCII-STEP`）。
3. **ASCII 清洗副本**：若存在非 ASCII 命名，切至 `L2 (mesh)` 后调用 `geometry_prepare(run_dir=..., step_path=...)` 将清洗副本写入 `setup/geometry/` 并自动登记产物。
4. **尺寸不符或非水密**：严禁强行用包络吞掉细节；退回 `work/geometry/` 经 FreeCAD 修补水密并完成 AI+人工双签核后再 `omp-fluent promote-geometry`。

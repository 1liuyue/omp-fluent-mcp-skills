# FreeCAD 流体域建模与双签核晋级（`references/freecad-modeling.md`）

1. **草稿隔离**：FreeCAD 建模脚本与 STEP 草稿一律写入 `projects/<slug>/work/geometry/`，严禁直接写入只读 `inputs/geometry/`。
2. **仅建流体域**：面向 CFD 仿真优先构建密闭水密流体域，并自动标注关键尺寸生成 `work/geometry/dimension-check.json`（含 `draft_sha256`、`ai_check`、`human_signoff`）。
3. **AI + 人工双签核晋级**：确认 `ai_check.status="verified"` 与 `human_signoff.approved=true` 后，执行带外命令 `omp-fluent promote-geometry <proj> <draft> --dim-check <json> --operator <name>` 哈希晋级入 `inputs/geometry/`。

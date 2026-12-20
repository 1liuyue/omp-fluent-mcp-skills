# 项目模板（`projects/_template/`）

复制本目录为 `projects/<slug>/` 以开始新项目（`projects/<slug>/` 被 `.gitignore` 隔离，不入主库）：

- `inputs/`：**全程不可变**，存放原始图纸（`drawings/`）、源几何（`geometry/`）、原始 Prompt（`prompts/`）、参考实验数据（`reference/`）及 `input_manifest.json`。
- `work/geometry/`：FreeCAD 等建模草稿区；双签核后通过 `omp-fluent promote-geometry` 哈希晋级至 `inputs/geometry/`。
- `memory/`：项目私有经验叠加层（`project/<slug>/*`）。
- `runs/`：单次仿真运行目录与自动投影的 `INDEX.md`。
- `reports/`：跨运行汇总交付报告。
- `scripts/`：仅本项目专用的参数化或批处理脚本。

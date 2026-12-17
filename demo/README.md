# Demo 演示素材

- `stack_fluid_domain.STEP`：示例几何输入（只读演示素材）。
- `chimney_small_1to50.step`：由 `stack_fluid_domain.STEP` 等比例缩放 1:50 得到的小型 3D 烟囱模型（源文件只读未改；bbox 0.56 × 3.4 × 0.34 m），已用 Fluent Meshing 生成 9,979 单元网格并通过 3D live smoke（11/11 PASS）。
- `chimney_freecad_small_1to50.step` / `chimney_freecad_small_1to50.FCStd`：通过 FreeCAD MCP（FreeCAD 26.3，localhost:9875）建模的 1:50 小型 3D 烟囱流体域（底座 D=0.16 m → 主体 D=0.12 m → 出口 D=0.08 m，高 3.0 m；单一有效实体）；已生成 12,059 单元 Fluent 网格并通过 3D live smoke（11/11 PASS）。
- `stack_chimney_small_1to50.step` / `stack_chimney_small_1to50.FCStd`：通过 FreeCAD MCP（FreeCAD 26.3，localhost:9875）导入 `stack_fluid_domain.STEP` 后等比例 1:50 缩放导出的小型 3D 烟囱模型（源文件只读未改；bbox 638 × 3654 × 338 mm；单一有效实体，体积 0.10552 m³）。已按 `test.md` 完成 78,646 单元网格稳态 CFD 实测（SST k-omega、SIMPLEC、残差 ≤1e-3、质量相对不平衡 1.68e-6，四截面速度云图见 `projects/sandbox/runs/stack-small-cfd-20261217T160311Z/figures_final/`）。
- `test.md`：原始仿真任务描述示例。

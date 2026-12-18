# Demo 演示素材

目录结构（参考 scut-comsol 的 examples/assets/bench 分层，本仓库用 demo 承载）：

- `inputs/`：只读输入
  - `stack_fluid_domain.STEP`：示例几何输入（只读演示素材）。
  - `test.md`：原始仿真任务描述示例（边界条件/工况依据）。
- `models/`：由输入生成的 1:50 小型 3D 烟囱模型
  - `chimney_small_1to50.step`：由 `inputs/stack_fluid_domain.STEP` 等比例缩放 1:50 得到（bbox 0.56 × 3.4 × 0.34 m），9,979 单元网格 + 3D live smoke 11/11 PASS。
  - `chimney_freecad_small_1to50.step` / `.FCStd`：FreeCAD MCP 建模的 1:50 烟囱流体域（底座 D=0.16 m → 主体 D=0.12 m → 出口 D=0.08 m，高 3.0 m），12,059 单元网格 + 3D live smoke 11/11 PASS。
  - `stack_chimney_small_1to50.step` / `.FCStd`：FreeCAD MCP 导入 `inputs/stack_fluid_domain.STEP` 后等比例 1:50 缩放导出（bbox 638 × 3654 × 338 mm，体积 0.10552 m³）；按 `inputs/test.md` 完成 78,646 单元稳态 CFD 实测。
- `examples/`：可复现场景契约
  - `stack_small_1to50.json`：几何/边界条件/网格/求解/截面/相似性模式与限制。
- `scripts/`：可复现脚本
  - `stack_small_model.py`：可选 FreeCAD MCP 建模/缩放；
  - `stack_small_cfd.py`：网格 + 求解 + 后处理，默认 light-policy run；
  - `freecad_mcp.py`：FreeCAD MCP 启动/执行/关闭辅助；
  - 详见 `scripts/README.md`。
- `results/`：提交入库的摘要/验收结果（来自最新 light run）。
- `assets/`：提交入库的关键图（如 `velocity_sections_combined.png`）。

## 运行

```powershell
# 可选：重新生成 1:50 模型（需要 FreeCAD + FreeCADMCP，见 docs/tools/freecad-mcp.md）
.venv\Scripts\python.exe demo\scripts\stack_small_model.py --freecad-exe "<FREECAD_INSTALL_DIR>\bin\freecad.exe"

# 网格 + 求解 + 后处理（默认 geometric-only；自动 init-run --policy-mode standard）
.venv\Scripts\python.exe demo\scripts\stack_small_cfd.py --stage all
```

产物写入 `projects/sandbox/runs/demo-stack-small-<UTC>/`（不入库），其中包含 `.evidence/` light 记录、`derived/simulation_summary.json`、`derived/run_config.json` 与 `figures/`。

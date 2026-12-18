# Demo 脚本

这些脚本是可复现的演示入口，输入/配置在 `demo/inputs/` 与 `demo/examples/`，运行产物写入 `projects/sandbox/runs/`（不入库）。

## 1. 生成 1:50 模型（可选 FreeCAD MCP）

```powershell
.venv\Scripts\python.exe demo\scripts\stack_small_model.py --freecad-exe "<FREECAD_INSTALL_DIR>\bin\freecad.exe"
```

需要本机 FreeCAD + FreeCADMCP（见 `docs/tools/freecad-mcp.md`）。不运行这一步也可以，仓库已有 `demo/models/stack_chimney_small_1to50.step`。

## 2. 网格 + 求解 + 后处理

```powershell
.venv\Scripts\python.exe demo\scripts\stack_small_cfd.py --stage all
```

- 默认创建 `projects/sandbox/runs/demo-stack-small-<UTC>/`，并用 `init-run --policy-mode standard` 写 light 记录；
- `--stage mesh|solve|post` 可分段运行；
- `--similarity geometric-only`（默认，入口速度沿用原型 6.75 m/s，非动力相似）或 `reynolds-matched`（按 Re 调整速度，会警告高马赫数）；
- 结果：`derived/simulation_summary.json`（含 `solver_history`）、`derived/run_config.json`、`figures/velocity_sections_combined.png`。

## 3. 只读审计

```powershell
.venv\Scripts\python.exe -m omp_platform.light_audit <run_dir> --write
```

（或 `omp-fluent audit-legacy-run <run_dir> --write`）

## 4. 导出可移植快照

```powershell
.venv\Scripts\python.exe demo\scripts\export_results.py <run_dir>
```

把 run 的 `derived/simulation_summary.json` 与 `derived/run_config.json` 复制到 `demo/results/`，并将仓库内的绝对路径改写为相对仓库根的路径，保证入库快照换机器可用。运行 summary 本身保留绝对路径作为证据，不改写。

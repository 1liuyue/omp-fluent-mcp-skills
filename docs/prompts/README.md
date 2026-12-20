# OMP Fluent 20 个实战 Prompt 示例库

以下 20 条 Prompt 均可直接复制发给已挂载 `omp-fluent` MCP 的 AI 助手使用，按仿真全生命周期分组。

---

## 一、环境、离线巡检与建项（1–4）

### 1. 本机环境体检与 29 工具握手
> 请调用 `env_probe()` 与 `api_discover()` 检查 `omp-fluent` MCP 服务、29 工具面、Python 环境和 `v242-sp0` Profile 状态。不要启动 Fluent，也不要修改任何文件。

### 2. 零许可离线体验 Tier A 全套演示
> 请使用 `fluent-data-offline` 引导我运行 `py -3.12 demo/run_tier_a.py`，汇总 6 个 Tier A 离线案例（STEP 审计、网格门禁、3D 矢量采样、$y^+$/GCI、踩坑召回、图件 QC）的结果并指出所有触发阻断的反例。

### 3. 创建隔离的新仿真项目
> 请帮我运行 `omp-fluent init-project projects <project_slug> --title "<项目标题>"`，并帮我填写 `projects/<project_slug>/project.json` 中的介质物性、目标质量流量与守恒容差。

### 4. 只读审计已有运行的全部产物与血缘
> 请使用 `fluent-data-offline` 调用 `case_inspect(run_dir="<run_dir>", verify_hashes=True)`，输出 6 个阶段目录的文件统计、Run DAG 血缘链以及 `solve/final/` 实时 SHA-256 核验结论，禁止启动 Fluent。

---

## 二、几何建模与三选一网格（5–8）

### 5. FreeCAD 根据图纸构建流体域并准备双签核
> 请参照 `docs/ai/freecad-geometry.md`，仅构建该设备的密闭流体域并将草稿 STEP、尺寸标注三视图和 `dimension-check.json`（含 `draft_sha256` 与 `ai_check`）写入 `projects/<slug>/work/geometry/`。不要写入 `inputs/geometry/`，等待我人工复核尺寸后执行 `promote-geometry`。

### 6. STEP 几何只读体检与非 ASCII 清洗副本
> 请调用 `geometry_audit(step_path="<step_path>")` 检查 ISO 头、长度单位、实体数量与非 ASCII 风险；如命中 `PF-MESH-NONASCII-STEP`，切换到 `mesh` 层调用 `geometry_prepare` 输出清洗副本到 `setup/geometry/`，严禁修改源 STEP。

### 7. 三种正交网格方法选型与质量门禁
> 请先召回 `memory_query(mode="l2", card_id="omp-public/selectors/meshing-method-selector")`，结合我本机许可与几何特征在 `fluent-watertight-polyhexcore`、`gmsh-hxt-bl-poly` 与 `external-mesh-import` 中推荐最合适方案，并调用 `mesh_audit` 按对应 `MeshProfile` 核验网格质量。

### 8. 离线 Gmsh 网格生成与 Fluent 多面体转换计划
> 本机无 Fluent Meshing 许可。请先用 `--dry-run` 预览 `scripts/gmsh_step_mesh.py`（设定 $h_0$、增长率与 `open_faces`）和 `scripts/fluent_poly_ingest.py` 的执行计划，确认无误后再执行并核验正交质量。

---

## 三、物理量级核算、受控求解与发散恢复（9–13）

### 9. 求解前物理量级核算与湍流模型选型
> 请调用 `physics_check` 计算本工况的雷诺数 $Re$、马赫数 $Ma$、动压、目标 $y^+=1$ 首层高度 $h_0$ 与入口湍流量，并召回 `omp-public/selectors/turbulence-model-selector` 给出模型选择依据。若 $Ma \ge 0.3$ 须明确提示可压缩性。

### 10. 完整稳态 CFD 仿真（冻结规格 + 带外授权 + Saga 事务）
> 请使用 `fluent-sim-flow` 完成 `projects/<slug>` 的稳态仿真：先冻结 `spec-snapshot.json` 并 `grant_manage(action="propose")` 给我 `challenge_nonce`；待我带外执行 `omp-fluent grant approve` 后，所有边界与模型修改均先 `cfd_transaction(dry_run=True)` 预览再提交。

### 11. 已有收敛结果安全续算（禁止重新初始化）
> 请先只读检查 `<run_dir>` 的 `run_status` 与最近有效检查点，确认无需重新初始化。给出续算步数、停止条件与监控量计划，并将续算结果通过 `--from-parent` 写入新的子运行目录。

### 12. 发散诊断与有界单变量恢复
> 当前求解出现残差震荡/发散。请先调用 `solve_monitor()`、`memory_query(mode="pitfalls", error_text="<报错>")` 与 `recovery_diagnose(...)` 排查根因：如触及负体积、`NaN` 等硬边界立即停机；否则每次只修改 **1 个** 数值参数并保留前后对比证据，严禁放宽验收标准。

### 13. 崩溃后 `unknown-interrupted` 事务核销
> 刚才 Fluent 意外中断导致事务进入 `unknown-interrupted`。请先只读汇总中断前后的检查点与状态差异，给我对应的 `omp-fluent recover-tx` 带外核销命令建议，核销前不要执行任何写操作或清理。

---

## 四、验证、参数化对比、科研出图与交付（14–20）

### 14. 壁面 $y^+$ 互斥分段核验
> 请调用 `validation_audit(mode="yplus", yplus_values=..., wall_treatment="low_re")` 检查壁面 5 个互斥区间的占比，结合 `omp-public/concepts/yplus-wall-treatment` 判断是否需要加密近壁网格。

### 15. 三套网格 GCI 网格无关性研究
> 请基于 `coarse`/`medium`/`fine` 三条 Run DAG 分支，调用 `validation_audit(mode="gci", ...)` 计算表观阶 $p$、Richardson 外推值与 GCI。若振荡或 $p \notin [1, 2]$，须诚实输出 `sensitivity_only + UNKNOWN`。

### 16. 实验/现场测点覆盖率与误差对账
> 请调用 `validation_audit(mode="field_coverage", planned_ids=..., observed_records=...)` 对照全部计划测点与仿真值，确保无漏点、无重复 ID、无近零分母失真。

### 17. 科研单图与多截面组合图（PyVista / ParaView 双后端）
> 请使用 `journal-figure`，按 `thesis-cn` 预设和 `geometry_locator_sections` 模板为 `<run_dir>` 生成统一 `viridis` 色标、带 `(a)`–`(d)` 编号的组合图与 `figure_manifest.json`（优先 PyVista，可选 ParaView `pvpython --batch`），并运行 ROI 空白、文本框碰撞与共享色标审计。

### 18. 安全清理中间检查点（保留终产与台账）
> 请切至 `deliver` 层先调用 `cleanup_run(run_dir="<run_dir>", dry_run=True, keep_latest_checkpoints=1)` 预览将删除的中间检查点与预计释放空间，确认 `solve/final/` 实时 SHA-256 全部通过且 `.evidence/state.db*` 受保护后再执行清理。

### 19. 踩坑蒸馏与免疫记忆晋级
> 刚才这次“报错 → 回滚 → 修正成功”的经历很有复现价值。请调用 `distill_pitfall` 生成一条 60–80 token 脱敏微坑位卡写入隔离区 `memory/candidates/`，待我审阅后给我 `omp-fluent memory promote-pitfall` 晋级命令。

### 20. 正式交付三角色异质审查与许可证排障
> （A 正式交付）本次涉及网格与边界改动，请按 `docs/ai/multi-model-review.md` 走 `cfd-planner → cfd-reviewer(预审) → cfd-runner → cfd-reviewer(异质终审)`，机械推进至 `EVIDENCE-COMPLETE` 后交我带外签发 `Physical PASS`。
> （B 许可排障）本机 Fluent 启动报许可签出失败，请使用 `ansys-license-recovery` 做只读端点发现与最小恢复，以功能探针 `PROBE_PASS` 为准（不设 `HashMismatch` 阻断）。

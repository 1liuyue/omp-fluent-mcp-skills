# 网格路线、原生质量与交接

## 先按源文件选路线

核对单位、实际维度、角色和区域，冻结 `mesh.method`、`profile`、`max_cells`、核数、内存、墙时和磁盘下限。坐标只换算一次。v4 的常规三维选项：

| 方法 | 输入与不能丢的约束 |
| --- | --- |
| `fluent-watertight-polyhexcore` | 已确认的单流体 STEP；按面积和空间位置核端口。另有 `source.kind=cad` 的声明式工作流，须显式给 `workflow_type`、允许的 `workflow_tasks`，导入绑定 `$SOURCE_PATH`，不接受任意脚本或路径 |
| `gmsh-hxt-bl-poly` | 单流体 STEP、简单平面端盖；棱柱层、HXT，可用局部球形 `refinements`。转多面体仍需 Fluent，核对转换前后面积和体积 |
| `external-mesh-import` | 已登记米制 Fluent `.msh` / `.msh.h5`；核对 `producer_tool`、`topology`、实际单元与边界类型，不给重划参数 |

STEP 先做[域与端口检查](geometry.md)。`selectors` 每个角色给非空面约束数组，显式指定 `remaining_wall`，覆盖全部边界且不重复。合并多面端口只施加一次总流量。尺寸、首层用米；`omp-fluent mesh-layers <config.json>` 检查层数、增长和双侧层厚是否挤占间隙，平行面候选不证明曲面最小间隙。`mesh_sizing` 是估算，不能把体网格和棱柱估计简单相加或当成最终数量。

## 预览和建网分开

- 仅预览用 `omp-fluent mesh-build <run_dir>`，缺 CAD 审查就报告，不能补跑外部程序。**实际 v4 STEP 建网**先单独执行 `omp-fluent mesh-build <run_dir> --prepare-cad` 绑定 FreeCADCmd 结果，再普通预览。
- 仅划网的正式提交：`omp-fluent mesh-build <run_dir> --task-scope mesh --preview-sha256 <摘要> --key <幂等键>`。或用[直接事务](layered-mcp.md)在 `mesh` 层预览并提交独占 `patch={"build_mesh": true}`，需空闲实机后端、`mesh` 和 `qualify`，不传面积。已有受控网格不重复建。另行登记有依据的 v4 面积才单独用 `patch={"register_boundary_areas": true}` 和顶层 `boundary_areas`（名称到正数，m²）；预览不登记，求解端不覆盖。
- 超出单元上限、角色歧义、拓扑或尺度错误，停在网格阶段。修订路线、尺寸或预算须在任务范围内重新冻结、预览、准入，保留原结果与已耗预算。

## 交接只看对应证据

1. `memory_query(mode="l2", run_dir=r, card_id="omp-public/contracts/mesh-to-solve")` 查当前工况。受控配方只传 `mesh_audit(run_dir=r)`，看 `handoff.verdict`、`reason`、`tx_id`、`mesh_sha256`、`native_check`、`topology`、`quality_gate.checks`。核对同事务 `volume.cas.h5`、`selected.json`、`quality.json`、`native-check.trn`、`native-quality.trn`、`ranges.json` 的组登记、哈希、面积和角色绑定。
2. 按冻结档案和更严的任务要求逐项列出最差实测值、限值、来源和判定：最小体积须有限且严格为正；正交质量、偏斜度和适用的纵横比用未舍入结果，多面体用程序合成的偏斜度。`N/A` 只表示该档案未设此限值。缺必需值、无效读数、原生告警、越限或文件漂移均暂缓。受控交接只在 `EVIDENCE-COMPLETE` 时进入求解预览；仅建网到此停止。
3. 另传 `h5_path` 或手填数值是独立诊断。未知尺度保留 `bbox_raw` 和 `coord_unit="unknown"`；核对 `garbled_zones` 和非有限坐标。`quality_audit.threshold_verdict`、`missing_metrics`、`invalid_metrics` 不证明已交接；CFF 面偏移比不是原生等角偏斜。无受控配方时 `no_controlled_mesh_recipe`，按来源核对适用原生证据，不能伪造交接。独立 `mesh-check` 用许可，计入对应 Run。

## 区域网格与求解后反馈

- v4 三维 `cad` 用声明式 Fluent 路线；多实体 STEP 可先 `omp-fluent mesh-regional <project_dir> --inspect` 核对体、面和归属，再按任务用 `--recipe <recipe.json> --child <slug>` 派生新网格项目。体必须唯一匹配，外壁不吞接触面，多接触分别选择。二维另用 `mesh-planar --help` 核对区域、边和厚度约束。外部生成的 `min_sicn` 与几何检查不是 Fluent 原生正交质量，`native_quality=pending` 不可报实测通过。区域面积由网格绑定，见[区域设置](physics.md)。
- 低雷诺数近壁要求用 `mesh_audit(run_dir=r, profile="low_re_feedback")` 单查分壁面实测 P95、首层和剩余预算。`hold` 不派生；仅在 `refine`、预算和任务允许时用 `omp-fluent mesh-derive <run_dir> <child_id>`，新 Run 独立验收。`mesh-compare` 的两点差异不是 GCI。

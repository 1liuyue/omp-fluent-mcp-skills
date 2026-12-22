# 三种正交网格方法与质量门禁（`references/meshing.md`）

v2 受控网格：先用 `api_discover(path="simulation_spec")` 核对 `source` 与 `mesh`，确认角色、单位、单元/时间/磁盘上限。切至 `mesh`，用 `cfd_transaction(patch={"build_mesh":True}, dry_run=True, ...)` 预览；带外激活 `mesh`、`qualify` 后同参提交。只接受 `state.db` 已提交、哈希仍匹配的 `setup/mesh/<method-id>/<tx_id>/volume.cas.h5`。预览和失败目录均不可作为求解输入。换路线或反馈调整要新 Run、新预览、新授权。

| 方法 ID | 适用场景 | 关键注意与回退 |
| --- | --- | --- |
| `fluent-watertight-polyhexcore` | 已确认的单个三维流体域 STEP | `selectors` 每个角色列出面约束数组，`remaining_wall` 明确指定剩余壁；歧义要求确认 |
| `gmsh-hxt-bl-poly` | 简单平面开口 STEP，含局部场加密 | 原生三维棱柱挤层、HXT，转多面体仍需 Fluent Solver 许可 |
| `external-mesh-import` | 已登记的米制 Fluent `.msh` 或 `.msh.h5` | 强制登记 `producer_tool`、`topology`、`coord_unit`，核对实际边界类型和单元拓扑 |

- **普遍硬阻断**：`min_cell_volume <= 0` 或非有限值一律 `BLOCKED`。
- **单位与空腔预检**：
  - 导入 STEP 前核查 `geometry_audit` 是否报告 `BREP_WITH_VOIDS`（触发 `PF-MESH-BREP-VOIDS` 提示，需确认流体域/内腔拓扑）。
  - 生成网格前调用 `omp_platform.meshing.validate_mesh_unit_config(...)`，防止 `mm` 模式下误传米制小尺寸（`< 0.05`）或在 Solver `read_mesh` 自动换算时重复缩放。
- 调用 `memory_query(mode="l2", card_id="omp-public/presets/mesh-profiles")` 查阅 4 套工况阈值。

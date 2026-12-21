# 三种正交网格方法与质量门禁（`references/meshing.md`）

所有网格产物按方法落盘于 `setup/mesh/<method-id>/`，永不覆盖历史网格；通过 `MeshProfile` 质量门禁后写入 `setup/mesh/selected.json`。

| 方法 ID | 适用场景 | 关键注意与回退 |
| --- | --- | --- |
| `fluent-watertight-polyhexcore` | **默认主力**：水密 CAD、常规内/外流与 CHT | 规避 `PF-MESH-ADD-CHILD`、`PF-MESH-ARGUMENTS-CACHE`、`PF-MESH-BOI-RELATIVE-LENGTH`；失败回退 `gmsh-hxt-bl-poly` |
| `gmsh-hxt-bl-poly` | 无 Meshing 许可 / 开源脚本批处理 | 使用 `scripts/gmsh_step_mesh.py` + `scripts/fluent_poly_ingest.py` 转多面体；注意 `Plugin(BoundaryLayer)` AGPLv3 提示 |
| `external-mesh-import` | 已有 ICEM / Ansys Meshing / 第三方 `.msh.h5`/`.cgns` | 强制登记 `producer_tool`、`mesh_topology`、`coord_unit`，过 `mesh_audit` 查 `bbox_raw` 与 `____` 乱码 |

- **普遍硬阻断**：`min_cell_volume <= 0` 或非有限值一律 `BLOCKED`。
- **单位与空腔预检**：
  - 导入 STEP 前核查 `geometry_audit` 是否报告 `BREP_WITH_VOIDS`（触发 `PF-MESH-BREP-VOIDS` 提示，需确认流体域/内腔拓扑）。
  - 生成网格前调用 `omp_platform.meshing.validate_mesh_unit_config(...)`，防止 `mm` 模式下误传米制小尺寸（`< 0.05`）或在 Solver `read_mesh` 自动换算时重复缩放。
- 调用 `memory_query(mode="l2", card_id="omp-public/presets/mesh-profiles")` 查阅 4 套工况阈值。

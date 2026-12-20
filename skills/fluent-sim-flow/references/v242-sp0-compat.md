# Fluent 24.2 SP0 适配要点（`references/v242-sp0-compat.md`）

1. **四轴诚实报告**：`official_support="unsupported-below-sp05"`，本机运行兼容性由 `omp-fluent profile generate|verify` 锁定 `profile-lock.json` 证实（许可仅看 `PROBE_PASS`，不设 `HashMismatch` 阻断）。
2. **高频避坑速查**：
   - Watertight 边界层用 `InsertCompoundChildTask()` 与 `task._task.Arguments`（`PF-MESH-ADD-CHILD`、`PF-MESH-ARGUMENTS-CACHE`）。
   - 通量报告用 `zones=` 且省去 `physics=`/`boundaries=`（`PF-FLUX-PM-BOUNDARIES`）。
   - 离散格式用 `discretization_scheme.set_state({...})`（`PF-DISC-ATTR-ASSIGN`）。
   - 离线 2D `SV_Y` 组分直接用 `h5py` 读取（`PF-VTK-CFF-2D-SVY`）。
   - Windows transcript 按 `gbk` 增量解码（`PF-TRANSCRIPT-GBK`）。

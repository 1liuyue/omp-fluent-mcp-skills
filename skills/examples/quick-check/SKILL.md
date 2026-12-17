---
name: quick-steady-cfd-check
description: Minimal standalone example skill for running a quick steady-state internal-flow CFD simulation (STEP -> mesh -> solve -> flux balance -> slice contours) directly on omp-fluent-mcp without fluent-sim-flow.
---

# Quick Steady CFD Check (Standalone Example)

This standalone skill demonstrates using `omp-fluent-mcp` directly under `policy="standard"` and `tool_profile="core"` with zero dependency on `fluent-sim-flow`.

## Workflow

1. **Geometry & preflight (offline)**:
   - Run `audit_step_geometry` on the read-only source STEP (create an ASCII copy inside the new run directory if non-ASCII labels are found).
   - Run `cfd_preflight` to check Reynolds number, wall-layer estimate, and host memory/disk headroom.
2. **Mesh & quality**:
   - `connect` in meshing mode, generate the mesh into `<run_dir>/case/`, verify quality with `mesh_quality` and `audit_mesh_h5` (minimum orthogonal quality > 0.1, zero garbled zone names), then `switch_to_solver`.
3. **Setup & steady solve**:
   - Discover target setting paths with `search_api` / `describe_path` before mutating.
   - Apply material, turbulence model, BCs, and discretization through `apply_cfd_transaction` (first-order warm-up → second-order convergence). For calls exceeding 30 s, poll `session_status` only.
4. **Verify conservation & render**:
   - Confirm residuals and monitor stability (`get_monitors`, `cfd_audit_run`) and global mass balance (`compute_flux_balance` < 0.1%).
   - Save `.cas.h5`/`.dat.h5` into `<run_dir>/case/` and `disconnect`.
   - Render requested cross-section velocity contours offline via `render_case_figure` (`cmap="viridis"`, shared range across sections, >= 600 DPI) and inspect every image visually before reporting.

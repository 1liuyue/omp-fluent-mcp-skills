---
name: my-fluent-workflow
description: Replace this with a concise trigger description explaining when the AI should activate this skill (e.g., "Run steady internal duct CFD checks with custom pressure-drop and contour deliverables").
---

# My Custom Fluent Workflow

> Copy this folder (`skills/templates/my-fluent-workflow/`) to your own skills directory and customize the sections below. `omp-fluent-mcp` already enforces source read-only protection, `apply_cfd_transaction` checkpoint/rollback, and honest NaN/missing-data reporting.

## 1. Domain Defaults (Customize Here)
- **Solver & physics**: e.g., steady 3D double precision (`3ddp`), Realizable k-epsilon / SST k-omega.
- **Mesh targets**: e.g., minimum orthogonal quality > 0.15, maximum skewness < 0.85, target `y+` range.
- **Stopping criteria**: e.g., scaled residuals < 1e-4, mass imbalance < 0.1%, outlet monitor drift < 0.5% over last 50 iterations.

## 2. Step-by-Step Sequence
1. **Preflight (zero license)**: run `audit_step_geometry` or `audit_mesh_h5`, plus `cfd_preflight` on the operating point.
2. **Inspect or solve**: `connect` → inspect with `summarize_setup` / `mesh_quality` → apply changes via `apply_cfd_transaction` (poll `session_status` for operations > 30 s).
3. **Verify**: check `get_monitors`, `compute_flux_balance`, and `cfd_audit_run`.
4. **Deliver**: render required planes offline with `render_case_figure` (using `viridis` or `RdBu_r`, never `jet`), visually inspect every image, and summarize key metrics with units.
5. **Cleanup**: call `disconnect` when finished.

## 3. Deliverables Checklist
- [ ] Run directory with saved `.cas.h5` / `.dat.h5` pair (source files untouched)
- [ ] Convergence & mass-balance summary table (values + units + iteration window)
- [ ] Visually inspected contour/vector figures

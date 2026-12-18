---
name: fluent-sim-flow
description: Run or audit Ansys Fluent 2024 R2 (v242) simulation workflows on top of omp-fluent-mcp. Covers preflight, meshing, steady/transient solves, convergence and conservation, validation, offline rendering, recovery, and optional strict delivery sign-off.
---

# Fluent Simulation Flow

One invariant: **claim = value + definition + provenance + verdict**. Missing evidence stays `UNKNOWN`; mechanical checks cap at `EVIDENCE-COMPLETE` and never replace human physical approval (`PASS`).

## What the MCP server already enforces

`omp-fluent-mcp` mechanically enforces four safety floors under every policy (`standard` and `strict`):
1. Source geometry, mesh, case, and data files are strictly read-only; all writes go to a dedicated run directory.
2. Direct `run_code` is disabled; every Fluent write goes through `apply_cfd_transaction` (checkpoint → execute → readback → rollback on failure).
3. Missing fields, failed loaders, and non-finite values (`NaN`/`Inf`) are never reported as zero or success.
4. Only close sessions owned by the server (`disconnect`); never kill external processes or expose `server-info` credentials.

## Two tracks: Standard (default) vs Strict Delivery

Check active server policy via MCP resource `omp://policy`:

- **Standard track** (`policy="standard"`, default for daily engineering & exploration):
  1. **Frame & preflight**: state objective, BCs, physics, and target metrics; run `audit_step_geometry` / `audit_mesh_h5` / `cfd_preflight` as needed.
  2. **Baseline**: inspect saved files offline first (`inspect_saved_case`), then `connect` → `summarize_setup` / `get_state` / `mesh_quality`.
  3. **Execute**: probe live paths (`search_api`, `describe_path`) before mutating; apply changes via `apply_cfd_transaction`; monitor via `get_monitors`, `compute_flux_balance`, `compute_boundary_flux`.
  4. **Verify & render**: confirm residuals, monitors, conservation, and near-wall `y+` (`cfd_audit_run`); render offline (`render_case_figure`) and visually inspect every delivered image.
- **Strict delivery track** (`policy="strict"`, for formal delivery, theses, or multi-model audit):
  - Read `references/strict-delivery.md` and MCP contract resources `omp://docs/gates`, `omp://docs/modes`, `omp://docs/steps`, `omp://docs/templates`.
  - Freeze run contract (`omp-fluent init-run` or `create_run`), obtain `Permission Grant`, close every declared gate (`omp-fluent validate-run <run_dir> --check-inputs`), and record named human `Physical PASS`.

## Core operating rules

- **Cheapest route first**: offline metadata (`inspect_saved_case`, `audit_mesh_h5`) → bounded sample (`get_field_data`) → reduction (`compute_field_reduction`) → flux (`compute_flux_balance` / `compute_boundary_flux`).
- **Async 30 s rule**: client tool calls time out after 30 s. While a long call runs, poll `session_status` only (`operation=` / `state=`); other solver tools return `operation_in_progress`.
- **Resumed field ≠ fresh init**: never re-initialize a resumed solution; ask before discarding solved fields, changing physics/BCs, or merging multiple wall zones.
- **Visual inspection**: file existence is not visual verification; inspect rendered figures before reporting them.

## Reference loading

| File | Read when | Owns |
| --- | --- | --- |
| [execution.md](references/execution.md) | before live meshing, setup, or solving | preflight, meshing task protocol, 6-step solve readiness, extraction |
| [pyfluent-api.md](references/pyfluent-api.md) | writing `apply_cfd_transaction` patches or PyFluent code | v242 API boundaries, FieldData vs SVAR, verified live-probe quirks |
| [recovery.md](references/recovery.md) | any tool error, divergence, stall, or license/resource issue | structured error routing, transcript diagnosis, bounded rollback ladder |
| [visualization.md](references/visualization.md) | rendering contours, vectors, meshes, stacks, or publication plots | 2D vs 3D split, colormaps, seam welding, 600 DPI & adversarial QC |
| [branches.md](references/branches.md) | transient, species, multiphase, rotating, CHT, parametric, or DPF | branch-specific setup deltas and convergence gates |
| [strict-delivery.md](references/strict-delivery.md) | `policy="strict"` or formal thesis/client handover | grant, gates, `omp-fluent validate-run`, optional review trail, signoff |

## Tested requests and boundaries

Read [workflow examples](references/workflow-examples.md) for executable calls. Check the current tool schema and return UNKNOWN for missing evidence. A read-only request never authorizes a live write. Escalate out-of-scope operations instead of silently changing modes.

Use [specialist tasks](references/specialists.md) for geometry, meshing, physics, convergence, recovery, validation, studies, optimization, reports and figures.

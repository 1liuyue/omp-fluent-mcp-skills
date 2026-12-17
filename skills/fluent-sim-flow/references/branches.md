# Physics & Study Branch Deltas

Read only the active branch when setting up or verifying specialized physics.

## Transient
- Record duration, `Δt`, inner iterations per step, write cadence, startup exclusion, and statistics sampling window.
- Verify inner convergence, conservation including accumulation, time-step sensitivity for quantitative claims, and cycle-to-cycle periodicity or statistical stationarity.

## Compressible & Energy
- Record equation of state, `operating_pressure` (gauge vs absolute, static vs total), temperature units, and energy balance (`heat_transfer` flux receipts).
- Disabling Energy collapses its child tree; re-enabling restores defaults—snapshot dependent settings first.
- For density-based compressible solves, tune `courant_number` rather than pressure-based URFs.

## Species, Trace Dilution & Radiation
- Always use double precision (`3ddp`) for ppm-level (`1e-6`) trace species. Place the bulk carrier species **LAST** in the mixture list (e.g., `(sf6 smoke)`) so trace species are solved directly rather than by `1 - Y_carrier`.
- After enabling `species-transport`, re-verify the fluid-zone material (do not leave default `air` when flue gas is specified) and explicitly set outlet backflow species to pure carrier (`Y_tracer = 0`).
- Specify actual hydraulic diameter `D_h` on small nozzles (avoid default viscosity ratio 10 on mm-scale inlets). For subtracted internal micro-nozzle cavities, grow boundary layers on main walls only and mark internal void regions `dead` in Fluent Meshing.
- Tracer convergence requires: (1) global and cross-section tracer mass balance (`< 0.1%–0.5%`), (2) zero negative `Y_tracer` cells, and (3) stabilized downstream mean/RSD monitors.
- Enabling species, combustion, or radiation can rewrite mixture/material assignments and discretization; snapshot before enabling and recover by reloading the saved case rather than toggling off.

## Multiphase
- Record Eulerian/Lagrangian formulation, primary/secondary phases, interaction laws, and per-phase conservation.
- Always initialize before `patch.calculate_patch` (VOF). Prefix multiphase field requests with `phase-N:`.

## CHT, FSI, Rotating & Porous
- **CHT**: keep Settings API thermal inputs in SI (`K`, `W/m^2`, `Pa`), slit dissimilar solid-solid interiors, and initialize before creating monitors on `shell_conduction` sub-interfaces.
- **One-way FSI**: solve flow first, record `include_pop_in_fsi_force`, freeze flow/turbulence before structural iterations, and read back `total-displacement`.
- **Rotating / periodic**: record frame (absolute vs relative), rotation axis/speed, and monitor torque/power. Disable DFT windowing (`None`, not Hanning) for periodic blade-passing acoustics over integer cycles.
- **Porous / sources**: record coefficients, units, direction, and active zone; never infer from filenames.

## Parametric, Grid (GCI) & DPF/Workbench
- **Parametric & GCI studies**: freeze common lineage and extraction definitions; keep every child run isolated; never omit failed points from trends. Use `cfd_audit_run` (`gci`) only when `1 <= p <= 2` and refinement ratios are asymptotic. Always pass absolute paths under the run directory to `export_design_table()`.
- **DPF**: verify case/data pairing, test one real value before bulk extraction, and treat surface-flux sums as signed per-face sums without renormalization.
- **Workbench**: connectivity (`workbench_status`) is not evidence of project update or solve; write only to authorized project copies.

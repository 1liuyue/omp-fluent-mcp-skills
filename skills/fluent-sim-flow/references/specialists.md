# Composable engineering checks

Use only the applicable sections. These are read-only actions of cfd_preflight or cfd_audit_run. An action operates on supplied values. It cannot observe a live solver unless a separate approved reader has collected those values.

| Task | Required evidence | Action and exit condition | Stop or redirect |
|---|---|---|---|
| Geometry | CAD units, unique boundary candidates, area and orientation | audit_step_geometry then compare areas against declared tolerances | ambiguous face, open shell or uncertain scale |
| Meshing | cells, dim, resource ceiling, y+ target | recommend_mesh_refinement then audit_mesh_h5 on a new grid | negative cells or RAM budget exceeded |
| Physics | SI rho, mu, velocity, diameter and area | operating_scales, compare Re and dynamic pressure, review Mach with temperature | missing properties or inconsistent regimes |
| Convergence | every active equation, units, aligned monitors, iteration, signed fluxes | get_convergence_report on multiple complete windows | missing, stale or non-finite frames. Use transient-specific checks for transients |
| Recovery | last valid checkpoint, previous attempts, observed change | explain_failure then evaluate_recovery with one changed parameter | no improvement, missing grant, uncertain rollback or exhausted budget |
| Validation | matched physics, three converged grids, same metric unit and definition | grid_study, review refinement ratios and confidence | oscillation, degenerate reference or changing BCs |
| Parametric | numeric levels and max_runs | plan_parameter_study, allocate independent runs, mark only audited point ids completed | reject mixed setup or budget overflow |
| Optimization | objective, constraints, design space and uncertainty | compare_runs on feasible points, confirm candidate at higher resolution | no extrapolation from surrogate alone |
| Report | approved scope and evidence receipts | generate_simulation_report for a steady summary, then include field provenance and inspection records | do not infer approval from MET |
| Figures | declared field, recipe, units and versioned run | render_figure_suite dry run first. Review every output as a preview | no publication before per-panel checks |

For resume, require both case and data hashes. Never initialize an existing solution to check connectivity. For a fresh run use plan_simulation, validate_simulation_plan, then let the authorized runner submit each approved transaction. A preview digest checks parameter consistency only. If settings drift, cancel the preview, refresh the baseline and repeat approval.

# Recovery Ladder & Failure Routing

Recover the smallest state, never mask the symptom. Never overwrite source inputs as a recovery step, and never kill external processes by name.

## Universal Sequence
1. Stop new mutations.
2. Classify state: `unchanged`, `completed`, `partial`, or `unknown`.
3. Preserve original error, `error_code`, `trace_id`, `solver_status`, transcript tail, and last good checkpoint.
4. Take the smallest reversible action below, read back the postcondition, and re-verify affected metrics.

## Structured MCP Error Classes
| `error_class` / Symptom | Smallest safe action | Never infer |
| --- | --- | --- |
| `configuration` (`profile_stale`, `ansys-root-profile-mismatch`) | Run `omp-fluent doctor`, fix config or regenerate v242 profile | Stale profile is safe because an earlier run passed |
| `precondition` (`unknown_surface`, `domain_required`, `invalid_fluent_path`) | Probe available names/domains; remove `%` from paths | Truncated list is complete, or newest files form a pair |
| `unavailable` (`not_connected`, `operation_in_progress`) | Poll `session_status` until `state=finished`; reconnect only after `disconnect` | Timeout stopped Fluent |
| `output` (`result_incomplete`, non-finite, empty array) | Inspect transcript/receipt; keep metric `UNKNOWN` | Empty or partial report is zero |
| `integrity` (source modified, cleanup failed) | Stop immediately; inspect diff or leaked owned session | Retry repairs a modified input |
| License checkout / `-95` / `ansyslmd` down | Route to `ansys-license-recovery` skill; **never tune numerics** | Restarting solver fixes daemon exit |
| RAM / Commit / disk pressure | Free memory, reduce field batch size, use offline/DPF route, checkpoint before continuing | Lowering memory guard creates headroom |

## Numerical & Meshing Diagnostics
Before tuning any numerical control, run `cfd_audit_run` (or `evaluate_recovery`) on the transcript and route by signature:

| Signature | First physical / mesh check | Allowed single-variable trial (from checkpoint) | Hard stop |
| --- | --- | --- | --- |
| `negative_cell_volume` | Mesh quality & topology | **None** — stop solving and repair/remesh in a new lineage | Numerics never cure negative volume |
| `divergence_amg` / `floating_point_exception` / `non_finite_residual` | Skewness, BC magnitudes, units, last change | Reload checkpoint; run 50–100 first-order upwind iterations before returning to second-order | Revert if residuals worsen; never clamp to hide divergence |
| `stall_detected` (steady stall) | Stalled equation, oscillating monitor, wake/separation | Lower one URF (pressure or momentum) OR tighten pseudo-time scale factor (`1.0 -> 0.2 -> 0.1`) | Stop and revert if monitor or mass balance degrades |
| `reversed_flow` | Outlet placement, back-pressure, domain length | Verify outlet backflow direction & turbulence/species; if geometry/BC must change, start new lineage | Never ignore persistent large-area backflow on flux claims |
| `turbulence_clipping` | Skewed boundary cells, inlet `k`/`epsilon`/`omega` | Verify inlet turbulence length scale / viscosity ratio before touching schemes | Never raise viscosity-ratio limit to hide defects |
| `boundary_layer_stair_stepping` | Prism growth rate, surface/core size jump | Adjust prism count/rate or align `MinSize * 2^k` tiers in a fresh mesh run | Never omit stair-stepped zones from `y+` coverage |

## Practical v242 Convergence Notes
- **Poly-hexcore pressure scheme**: keep `discretization_scheme["pressure"] = "second-order"` with `warped_face_gradient_correction=True` (switching to `"presto!"` on polyhedral meshes can amplify face-pressure noise 3–4×; reserve `"presto!"` for hex/structured swirling grids).
- **High-L/D swirling continuity limit-cycle**: when momentum/turbulence residuals and mass balance (`< 0.05%`) are converged with zero clipping/backflow warnings, tighten `time_step_size_scale_factor` stepwise (`1.0 -> 0.2 -> 0.1`) with `WFGC=True` and `high_order_term_relaxation=True`. If physical vortex shedding persists, verify 50-step target monitor drift `< 0.1%` alongside `< 0.1%` mass balance, or switch to transient URANS.

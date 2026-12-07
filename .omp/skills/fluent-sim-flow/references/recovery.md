# Recovery ladder

Recover the smallest state, not the symptom. Append an event before retrying.

## Universal sequence

1. Stop new mutations.
2. Classify state: unchanged, completed, partial, or unknown.
3. Capture the original error, machine code, trace id, solver status, transcript tail and current values.
4. Protect the last good checkpoint.
5. Choose the smallest reversible action below.
6. Read back the postcondition and re-run invalidated gates.

## Failure routing

| Failure | Route |
| --- | --- |
| target license checkout, vendor daemon or service unavailable | `references/license-recovery.md`; return only on a controlled probe |
| low memory, commit or disk, client memory failure, unexpected solver exit, competing sessions | `references/resource-recovery.md`; preserve mode and contract |
| a tool returns a structured error | the class table below, then `references/adapters.md` for route semantics |
| anything else | the generic table below |

Do not inline a recovery procedure from another reference; follow the authoritative one.

## Structured tool errors

Match by `error_class` when the tool returns one (`configuration`, `precondition`, `probe`, `output`, `integrity`, `unavailable`). Otherwise match the representative code. Do not parse prose, and do not use a retry as a substitute for reading the postcondition.

| Class | Representative codes | Smallest safe action | Never infer |
| --- | --- | --- | --- |
| configuration or contract | `profile_missing`, `profile_unreadable`, `profile_stale`, `profile_configuration_error`, `ansys-root-profile-mismatch`, `ambiguous-ansys-root`, environment not configured, interpreter/root not found | BLOCKED for that capability; fix configuration or choose another route | a stale profile is safe because a previous run passed, or the newest installation is the intended one |
| precondition or input | missing or mismatched input pair; invalid comparison input; `unknown_surface`; `domain_required`; `unknown_domain` | trust absence only when `surface_discovery.complete` is true; otherwise probe membership directly, then correct the input, pair, name or domain. Several domains require an explicit domain; do not assume mixture | a truncated allowed-value list is complete, or the newest files form a pair |
| probe or state | `path_probe_failed`, unknown operation path, inactive path | preserve UNKNOWN probe booleans and the error, recheck session/data load, retry the probe once, then block or rediscover live | a failed probe proves the path absent or inactive |
| output | `result_incomplete`, report/script/parse failure, non-finite or missing output | treat the measurement as absent; inspect the log; retry once with a bounded scope; keep the metric UNKNOWN | an empty or partial report is a successful zero |
| integrity or cleanup | input modified; cleanup failed | BLOCKED; preserve evidence; inspect what changed or what remains running | a retry repairs a modified input or leaked process |
| backend unavailable | catalog, index or server unavailable | stop retrying; use live probes; restart only an owned server process | repeated indexing will eventually succeed |

### New live/offline tool errors

- `invalid_fluent_path`: move the case/project/journal to a path without `%` (Fluent expands it as a format specifier), reload the case if needed, then retry; never work around it by renaming zones or ignoring the error.
- `unknown_field` / `unknown_monitor_set`: use the returned `available`/`available_fields` list, re-read after data load or initialization; never treat absence as zero.
- `field_data_unavailable` / `monitors_unavailable`: inspect load/initialization state and the original message; do not retry blindly.
- `insufficient_memory`: free host memory, reduce the surface/time set, use DPF/offline reduction, or export the field under a validated run directory; do not lower `OMP_PYFLUENT_FIELD_MIN_FREE_BYTES` without measured headroom.
- `interrupt_unavailable` / `interrupt_failed`: re-read `solver_status`; if the solve is still running, record the failure and wait for `state=finished` rather than reconnecting.
- `semantic_search_unavailable`: install the optional `nltk` extra or use wildcard/whole-word mode; never label wildcard hits as semantic.
- `exposure_level_unsupported`: stay on stable objects and record the degraded discovery route.
- `snapshot_output_exists` / `snapshot_incompatible` / `snapshot_zone_mismatch` / `snapshot_failed`: choose a new output path; for apply mismatches reload the original case and establish a new lineage; never force a zone rename.
- `journal_exists` / `journal_already_active` / `journal_not_active`: stop the active journal or choose a new file; never overwrite a journal silently.
- `resilient_not_enabled` / `resilient_enable_failed` / `resilient_control_failed`: resilient mode is launch-time; use `resilient_mode`/`resilient_config` on a launch/factory call, or fall back to manual checkpoints. An attached session cannot be retrofitted, and a failed enable is not retried on the same session. `wait_for_standbys` officially returns a readiness boolean; `auto-resync`/`ready_for_failover` are adapter extensions, not failover proof. Reload or reconnect if readiness is false.
- `not_meshing_session` / `switch_to_solver_failed`: verify session kind and whether the session is two-dimensional meshing (which cannot switch); after a failed switch, disconnect and reconnect rather than reusing the dead meshing handle. Use `switch_to_meshing` only when the live API and documentation expose and support it; a class attribute alone is not proof, and the local baseline raised a runtime error requiring a later product.
- `BetaFeaturesNotEnabled`: enable beta features on the session before the beta workflow; do not treat an unavailable beta object as a missing physical model.
- `FileSession` empty array or missing field: check `.size` and the warning, then leave the metric `UNKNOWN`; never write zero or infer that the model is off.
- deprecated `add_*`/`get_*` field methods or `new_transaction()`: move to `get_field_data`/`new_batch`/`set_state`; deprecation does not make the old route valid evidence.
- legacy `rp_vars` `TypeError`/`NameError`: verify the name and declared type, then record the legacy bypass; do not use a legacy read as a substitute for a failed settings probe.
- repeated monitor rows: deduplicate by iteration before computing a slope, mean or stability window; duplicate points are not additional samples.
- `parametric_study_unavailable`: initialize the study or use `run_code` + `probe_path`; do not fabricate an empty study.
- `file_session_failed`: check the interpreter, file pair and stderr tail; keep the input hashes and do not retry with a modified file.

A process-level circuit breaker survives the failed call. Record the degradation and the route actually used; a restart is a lifecycle action, not a retry.

## Generic failures

| Failure | Smallest safe action | Never infer |
| --- | --- | --- |
| timeout or cancel | read `session_status` notes for `operation=` and `state=`; while `state=running`, every other solver call returns `operation_in_progress` and must not be retried; when `state=finished`, use its status, error_code, and `receipt=` file | the client timeout stopped Fluent, or `connected: false` during `operation=connect state=running` means no session |
| solver-role switch | if notes contain `session_handle=detached`, disconnect that handle before any new connect | a second connect attaches to the process the dead handle still owns |
| case/data load mismatch | stop; verify pair identity, zones and metadata | newest files form a pair |
| partial settings write | read every target and dependency; repair from checkpoint or complete the intended group | an API failure rolled back |
| long fresh solve interrupted | resume from the newest checkpoint case+data pair, skip re-initialization, append a `recovery` event with the checkpoint and iteration | the pristine input case is an equivalent resume point (it carries the old boundary values) |
| two writers in one run directory | stop both, discard the mixed evidence, reset the Frame and rerun under one ownership lock | a repaired event log restores provenance |
| inactive or unsupported path | re-discover activity, allowed values and the current API | another release uses the same path |
| invalid mesh or topology | stop solving; repair or remesh in a new lineage | numerics can cure a negative volume |
| divergence or non-finite field | checkpoint diagnostics; inspect mesh, BCs, sources, units and recent changes; revert the last change | zero or clipped output is usable |
| steady convergence stall | locate the equation, monitor or local region that stalls; change one numerical control with reason and a bounded retry | a low global balance proves local convergence |
| transient instability | test a smaller Δt or more inner iterations from the last good time; preserve physical duration | fewer time steps represent the same solution |
| excessive clipping or limits | locate affected cells/zones and the physical cause before changing limits | clipping is harmless because residuals fall |
| conservation failure | verify sign, flux set, denominator, all boundaries, sources and accumulation, then diagnose the solution | a net near zero alone proves correctness |
| missing field or result | verify model, result set, location and reader support | missing means zero or model off |
| corrupt or blank figure | inspect raw data, selection, camera and rendering backend; regenerate | file creation means valid visualization |
| failed gate | fix and remeasure, record `FAIL-ACCEPTED` with authority and consequence, or BLOCK | an accepted failure becomes PASS |

## Numerical changes

Relaxation, schemes, time scale, pseudo-transient settings and initialization guesses may change one controlled variable at a time. Model, material, BC, source, geometry or mesh changes are physical or setup changes: return to Frame, revise lineage and invalidate dependent evidence.

Before changing any numerical control, run `scripts/diagnose_transcript.py` on the transcript (or read operation receipt `diagnostics`) and route by signature:
`license_checkout_failed` 不在下表里。它走 `references/license-recovery.md`，不改松弛因子、离散格式或湍流模型。


### Divergence or non-finite field

`divergence_amg`, `floating_point_exception` and `non_finite_residual`.

### Invalid mesh or topology

`negative_cell_volume`. Stop solving; do not try a numerical cure.

### Reversed flow

`reversed_flow`. Outlet backflow, not a convergence stall.

### Turbulence clipping

`turbulence_clipping`. Do not raise the viscosity-ratio limit to hide it.

### Meshing workflow and boundary layer

`meshing_boi_missing_labels`, `meshing_task_failed`, and `boundary_layer_stair_stepping`.

| Signature (`diagnose_transcript.py`) | First physical/mesh check | Allowed single-variable numerical trial (record before/after) | Rollback & hard boundary |
| --- | --- | --- | --- |
| `meshing_boi_missing_labels` | verify inserted task is `create_local_refinement_regions` (under `Add Local Sizing`) rather than `modify_mesh_refinement` | set `CreationMethod="Box"` and `BoundingBoxObject.SizeRelativeLength="Directly specify coordinates"` on `task._task.Arguments`, and create each box via `AddChildAndUpdate()` | never fall back to leaving BOIs uncreated while reporting local refinement applied |
| `meshing_task_failed` | read `task._task.Arguments` and probe `.is_active()` on conditional fields (`BufferLayers` requires `UseSizeField == "no"`) | omit inactive fields when a BOI size field is active, or check surface `OriginalZones`/`AppendMesh=False` before surface remesh | do not re-call a different workflow factory on the same session; start cleanly or restore last good checkpoint |
| `boundary_layer_stair_stepping` | locate reported stair-step zones and inspect surface/poly size jump (`first_height`, `layers`, `rate`, local corner sizing) | tune prism layer count/growth rate (e.g. smooth outer layer transition) or align `MinSize * 2^k` core tiers in a fresh mesh run | never omit or zero out reported `stair_step_locations` in `derived/mesh.json`, and exclude stair-stepped zones from covered `wall_resolution` area |

| Signature (`diagnose_transcript.py`) | First physical/mesh check | Allowed single-variable numerical trial (record before/after) | Rollback & hard boundary |
| --- | --- | --- | --- |
| `divergence_amg` / `floating_point_exception` | mesh skewness/orthogonality, BC magnitudes, units, recent mutation | reload last good checkpoint; cold-start 50–100 iterations with first-order upwind or hybrid initialization before returning to second-order | revert to checkpoint if residuals worsen; never mask with arbitrary clamping |
| `steady convergence stall` (`stall_detected`) | stalled equation, oscillating monitor, local separation/wake | lower pressure/momentum under-relaxation factor (one variable at a time) or enable/tighten pseudo-time step; test bounded segment | stop and revert if monitor or balance degrades; never substitute URF tuning for convergence |
| `reversed_flow` | outlet placement, back-pressure value, domain length | inspect affected `entities` zone; verify outlet backflow direction/turbulence specification; if geometry/BC must change, return to Frame | never ignore persistent large-area outlet backflow on quantitative flux claims |
| `turbulence_clipping` | skewed boundary cells, inlet turbulence length scale / viscosity ratio (`scripts/cfd_calc.py inlet-turbulence`) | inspect clipped cell count trend across iterations; verify inlet `k`/`epsilon`/`omega` magnitude before touching scheme/URF | never raise viscosity-ratio limit to hide an inlet/mesh defect |
| `negative_cell_volume` | mesh check & topology | none — stop solving and repair/remesh in a new lineage | numerics cannot cure negative volume |

Reinitializing a resume discards the saved field. It requires explicit authorization and a new `fresh-solve` lineage.

- **High-$L/D$ swirling continuity limit-cycle**: when momentum/turbulence residuals and mass balance (`< 0.05%`) are converged with zero `reversed_flow`/`turbulence_clipping`/`AMG` warnings, yet scaled continuity oscillates on a limit-cycle, first check Hybrid-initialization low-denominator scaling and tighten `time_step_size_scale_factor` stepwise (`1.0 -> 0.2 -> 0.1`) with `warped_face_gradient_correction=True` and `high_order_term_relaxation=True` (verifying every setter via `get_state()`); if a residual floor persists from bend/sump vortex shedding, transition to transient URANS rather than over-damping steady URF.
- **Poly-hexcore pressure discretization & 50-step monitor closure**: on polyhedral-dominant (`poly-hexcore`) meshes, keep `discretization_scheme["pressure"] = "second-order"` with `WFGC=True` (switching to `"presto!"` can amplify polyhedral face-pressure noise and worsen continuity by 3–4×; reserve `"presto!"` for pure-hex/structured swirling grids). To close a steady RANS run on a physical limit-cycle under Ansys 4-criteria guidelines, attach per-iteration `report_definitions.surface` + `report_files` on the target measuring plane and inlet/outlet, run a 50-step verification segment, and confirm `< 0.1%` monitor drift alongside `< 0.1%` global mass imbalance.

## Hard limits

- Never overwrite a source input as a recovery step. Create a new file and repoint the lineage.
- Never rebuild a failing global index repeatedly; switch to targeted live probes.
- Never kill processes by name. Close only sessions, servers or child processes this run owns.
- Never retry an integrity or cleanup failure to make the report pass.
- Never turn an unavailable capability into a zero, a default, or a synthetic success.

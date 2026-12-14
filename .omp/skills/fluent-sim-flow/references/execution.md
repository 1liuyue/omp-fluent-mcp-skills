# Execution protocol

Owns the live-operation sequence. Route capabilities through `references/adapters.md`; discover live objects instead of copying paths from another release.

## 1. Preflight

1. Read live solver executable/version/patch, client/dependency versions, tool schemas (`run.json.adapters` — never reuse a prior session's snapshot), license availability, and run-directory free space.
2. Check session status: distinguish owned vs attached sessions and active solves vs idle solvers.
3. Probe the client API surface actually present: `using`, `ansys.fluent.core.offline` classes, `fields.field_data/field_data_streaming/solution_variable_data/solution_variable_info`, `VariableCatalog`, and `switch_to_meshing`. Record `settings_source`, session kind and launch-time properties; a missing name stays a capability gap, not a cached fact.
4. Record mode, dimensions, solver/meshing role, precision, processors, UI mode, working directory, and cleanup policy.
5. Confirm absolute paths for inputs/outputs; pair case and data by metadata, zones, and result identity, not mtime alone.
6. On a degraded route, record the four compatibility fields (and profile fingerprint) before any mutation.

**Stop here** on incompatibility, unavailable license, unknown session ownership, cleanup failure, or uncertain case/data pairing.

## 2. Connect or launch

- Prefer the project's live integration and the client's `from_install/from_connection/from_pim/from_container` factories; pin product version explicitly in multi-version installs.
- Use `using(session)` or an explicit `settings_source` around settings operations; outside that context, top-level settings are not active.
- For an attached session, record `cleanup_on_exit` and do not assume `exit()` owns the process. Launch-time properties such as resilient mode, container/PIM options and cleanup cannot be retrofitted after attach.
- Default to minimum practical resources and no GUI for inspection.
- Treat any timeout/cancellation as unknown state; recheck `session_status` / `solver_status` before repeating stateful calls.
- Clean up owned sessions in `finally`; disconnect attached sessions without exit unless authorized. Cleanup failure blocks delivery.
- Run at most one comparison/extra-session operation at a time unless measured headroom supports more.

Evidence: credential-free endpoint, version, health, ownership, launch args, tool inventory, transcript paths.

## 3. Load and baseline

Load case before paired data, then capture in bounded queries: dimensions, scale/units, cell/face counts & zones; active models/phases/species/materials; BCs, sources, operating/reference values; solver mode, numerics, URF/time scale, init/iteration/time state; report definitions, monitors, stopping rules, fields; mesh topology/quality when Mesh gate applies.
For a saved pair, probe `ansys.fluent.core.offline.CaseFile`/`DataFile` for parameters/RPVars/mesh metadata, then `inspect_saved_case` or `FileSession` for field names/ranges and one finite sample before any live load. Declare `field_route`, `domain_name`, `zone_names`, `units` and `settings_source`; `solution_variable_info` is only needed for zone/SVAR work. After initialization, and after the first bounded iteration segment for data-bearing monitors, call `get_monitors` for the declared monitor sets, dedupe streamed rows by iteration, and record the tail in `derived/monitors.json`; a monitor tail is not convergence by itself.

Probe offline file readers before trusting them: if a reader cannot supply reductions, face centroids, or normals, route to DPF or a live solver report (or leave the gate `UNKNOWN`). Read one representative state before batching; empty/`None`/inactive/missing fields are evidence states, never zeros.

## 4. Discover before mutation

Write modes in `references/modes.md` hand off mutations to `cfd-runner`, which executes the narrowest sequence:
1. find settings/API path or named object (`search_api` first, then `probe_path`/`describe_path`);
2. probe existence, activity, kind, writability;
3. read allowed values, help, or template; use `settings_outline` and `get_active_child_names`/`get_active_command_names` when active children/commands, exposure level, defaults or units matter;
4. read current state with `get_state()`/`state_with_units()`; use `set_state()` rather than direct leaf assignment;
5. checkpoint when rollback requires reload;
6. validate smallest mutation;
7. execute;
8. read back the same path and dependent settings.

Stop retrying catalog/index search if unavailable, version-mismatched, or circuit-broken — fall back to live probes and record the degraded route. Generate code only against documented settings interfaces after discovery. Static validation proves syntax/policy only; declare side effects regardless of missing annotations.

**Live tool concurrency**: `get_monitors` and `interrupt_solver` are allowed while a solve runs; `get_field_data`, `compute_field_reduction`, `case_snapshot`, `journal_control`, `resilient_control` and `switch_to_solver` are lifecycle-guarded and return `operation_in_progress` instead of queueing.

### Snapshot, journal and resilient

- `case_snapshot` `capture` writes a new case file; `apply` replaces the current case (and mesh unless `include_mesh=false`). Checkpoint or snapshot before a branch, and record the source lineage; apply validates dimension/version and zone names, and referenced UDF/profile files are not copied. A live probe confirmed that apply reloaded the case and restored a changed solver setting; still re-read every affected path after apply.
- `journal_control` `start` before a mutation batch, `stop` after it; the underlying journal may create or overwrite, so choose a new path or verify content. Keep it under the run directory and record its SHA-256. `topy` conversion is a launch-time action, not a post-hoc journal query; a live probe wrote a Python file whose body called `execute_tui` for the recorded TUI command.
- Resilient mode is a launch-time property: configure `resilient_mode`/`resilient_config` on a launch or factory call, not on an attached session. MCP `connect_kwargs` works only when `connect` itself launches. Use typed `ResilientConfig`/`CheckpointConfig`/`PoolConfig`; `resilient_control` checkpoint/rollback/undo/redo are recovery events. Record before/after values, `active_session` for field reads after failover, and invalidate every affected downstream gate. A checkpoint is not a gate `PASS`; `wait_for_standbys` returning true is not a solved result.

## 5. Mesh and setup mutations

- **Input lineage**: copy inputs into the run directory. For CAD/STEP files with non-ASCII labels (e.g. `freeparts-____`), keep source read-only and create a traceable ASCII-only copy under `<run_dir>/geometry/` with a B-Rep/coordinate parity manifest.
- **Freeze before meshing**: lock geometry units, workflow, named selections, global/local sizing, boundary layers, and quality targets; write readback to `derived/mesh.json` (missing zones stay in `absent_controls`). Report absolute `Hex` count, `Hex%`, `max_aspect_ratio`, and `stair_step_locations` (note `poly-hexcore` counts wall prisms under `poly`).
- **Multi-wall merge**: when >1 boundary zone is neither inlet nor outlet, ask the wall-merge question in `references/modes.md#wall-zone-merge` first. In Watertight, keep CAD faces separate through surface mesh, `Update Regions`, `Add Boundary Layers`, `Generate the Volume Mesh`, and `Improve Volume Mesh`; merge post-volume (`merge_face_zones`), verify relative area diff `< 1e-3`, stage collision-safe temp renames if needed, and recheck quality.
- **Surface-mesh gate**: before volume fill on curved/trimmed surfaces, verify actual surface edge length, sliver aspect ratios, and visual rendering; never rely on volume optimization to fix bad surface triangles.
- **Volumetric BOIs & octree alignment**: insert Watertight BOIs via `create_local_refinement_regions` under `Add Local Sizing` (never `modify_mesh_refinement` under `Update Regions`), set `CreationMethod="Box"` and `BoundingBoxObject.SizeRelativeLength="Directly specify coordinates"`, add via `AddChildAndUpdate()`, and read back child count. Align `Surface MinSize` so BOIs and `HexMaxCellLength` fall on `MinSize * 2^k` octree tiers; probe conditional controls (`BufferLayers.is_active()`, active only when `UseSizeField == "no"`) before writing. A beta workflow requires `enable_beta_features()` first; a two-dimensional meshing session may expose `switch_to_solver()` but rejects it (`RuntimeError: menu not found` in the live baseline), and `switch_to_meshing` exists only when the live API/documentation exposes and actually supports it. Class-attribute presence is not capability; probe the transition.
- **Post-write cleanup & audit**: remove duplicate `*_workflow_files/` scratch dirs after verifying `.msh.h5`, and run recursive HDF5 audit (`audit_mesh_h5`) over nested `meshes/1/cells/ctype`.
- Create interfaces before topology checks. Group setup changes small; log path, old/new values, units, reason, and readback. Physics changes invalidate dependent solution evidence.

### Meshing workflow task protocol

1. Open the workflow factory once. Argument-free re-calls may return the open workflow (warning proves args kept); re-calls with args or switching factories (`watertight`, `fault_tolerant`, `two_dimensional_meshing`, `topology_based`, `load_workflow`, `create_workflow`, or `_..._workflow`) are refused — a new workflow requires a new session.
2. Read/write live task arguments on `task._task.Arguments` (public `arguments()` cache is not readback).
3. Write only the delta and read back raw state in the same call as execute.
4. Execute once; read completion/error state and produced objects before advancing (distinguish geometry-object vs mesh-object zone inventories).
5. Insert compound children with the live insert op and verify child list readback.
6. After `switch_to_solver()`, the meshing object is dead; use the returned solver and verify `session_status` `connected: true` (`session_handle=detached` requires disconnect before reconnect).

Discover task/argument shapes live; wrapper errors or crashes leave the task `UNKNOWN`/`FAIL`. Call `meshing_status` before and after task edits to record the open workflow type, task names and bounded task state. `switch_to_solver` is a separate session transition: after it, the meshing object is unusable; two-dimensional meshing rejects the call; `switch_to_meshing` exists only when the live API/documentation exposes and supports it. Verify `session_status` and use the returned solver only.

## 6. Solve

Verify Mesh and Baseline are not fatally failed, then complete the **6-step numerical readiness check**:
1. **Formulation & conservation**: steady/transient, compressibility, gravity, energy/species, conserved flux set;
2. **Turbulence & near-wall**: match model to mesh `derived/mesh.json` `boundary_layer` first-layer height and target y+ (`scripts/cfd_calc.py yplus` sizes design targets only, never satisfies `wall_resolution`);
3. **Topology & boundaries**: read back every zone name, role, interface, and wall-merge decision live;
4. **Properties & inlet turbulence**: derive Re and `k`/`epsilon`/`omega` deterministically via `scripts/cfd_calc.py`;
5. **Discretization & limiters**: record P-V coupling, gradient reconstruction, momentum/turbulence schemes, URF/pseudo-time;
6. **Monitors, stopping & checkpoints**: freeze monitors, stopping criteria, max work, checkpoint cadence, abort rules.

Declare explicit initialization (fresh vs resume without init) and transient parameters (Δt, inner iters, duration, write cadence, startup exclusion, stats window). Run a bounded preliminary segment, inspect residuals/monitors/clipping/balance, then continue within budget. Use the direct `settings.solution.run_calculation.interrupt()` or `interrupt_solver`; callbacks may hold the solver, so unregister or release the hold before nested iteration. Deduplicate streamed monitor rows by iteration and save the tail. On the declared abort condition re-read `solver_status`/`actual_iteration` before any retry. Numerical changes emit an event and invalidate prior convergence evidence. Save checkpoints and finals as case/data pairs.

### Long fresh solves

- **One owner per run dir**: lock on run dir and refuse if recorded pid is alive; if two writers interleave, discard mixed evidence and restart from Frame.
- **Measured abort threshold**: load once, measure steady-state remaining commit, then set abort floor with margin (avoid false first-batch blocks).
- **Resumable checkpoints**: resume from the saved checkpoint case/data pair (which carries mutated BCs), skip re-init, log a `recovery` event, and retry the failed segment.
- **Iteration parsing**: read the leading iteration column, not the trailing countdown columns.

## 6a. Compatibility-closure smoke run

Qualify degraded routes on a small first-party case with strict work bounds: record tool inventory, handshake, pinned versions/profile, four compatibility fields, load, live probe, validated reversible mutation, init/resume choice, bounded iterations, one finite result, save/reload/repeat result, source metadata, and cleanup. Proves runtime compatibility only — never physics or official support. Record static-validator defects separately rather than silently bypassing them.

## 7. Extract, post-process, persist & close

Define every metric before calculation (entity/zone/frame, field/phase/component, node/face/cell location, time/set/window, weighting/integration, units/reference/sign). Verify one real value before batching; separate raw exports from derived tables. Use the evidence cost ladder: metadata, bounded sample, reduction, zone array, then flux/DPF. `get_field_data` returns bounded samples; `compute_field_reduction` needs a declared expression/location/`Weight`. Use `solution_variable_data` only for zone-array needs, with explicit `domain_name`/zones; a write is a separate authorized mutation and must be read back. A live probe wrote one cell-zone `SV_T` array and read back zero maximum difference; do not generalize that success to a different domain, zone type or field. Use `new_batch()` for related requests, chunk by surface/time/field, and release arrays before the next batch. TUI/Scheme values use current Fluent units; convert them to the settings/report units before comparison. If a caller needs full arrays, write them under the run directory with `run_code` and register the file as evidence.

- **Conserved fluxes**: record signed flux set, denominator, sign convention, solver-reported net, and independently recomputed net separately; single-sided sets or missing denominators yield `null` relative imbalance.
- **Figures**: register full provenance in `outputs.json` and visually inspect images (see `references/visualization.md`).
- **Close**: write event log, gate report, output manifest, and final status before cleanup; verify outputs, unchanged inputs, and proven session/child cleanup.
- **Residual & monitor extrema**: compute `min`, `max`, `mean`, and `last` strictly from the complete persisted CSV or full `get_monitor_set_data` array and report the exact iteration index (e.g., `min=3.00e-2 @ iter 1059`); never substitute an intermediate polling snapshot or eyeballed tail line for a stage extremum.
- **Mandatory set-and-readback provenance**: every solver numerical mutation must record `before = obj.get_state()` and `after = obj.get_state()` in `events.json`; any skipped or errored setter must stay flagged as failed and must never be summarized as applied.

## Idempotency

Check each mutating step's postcondition before retrying:
- already true → record earlier success, do not repeat;
- false with unchanged precondition → retry once after diagnosis;
- partially true or unknown → inspect or reload checkpoint first;
- input/contract changed → return to Frame.

Readback — never retry count — decides whether state changed. Follow `references/adapters.md` for timed-out calls.

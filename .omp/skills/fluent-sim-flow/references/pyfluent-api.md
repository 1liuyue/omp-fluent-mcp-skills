# PyFluent API surface and capability boundaries

Owns exact client-side names and the capability gates that the generic workflow must probe before use. This file states API facts, not product-version promises. A missing name is a capability gap for that live environment, not a reason to invent a fallback value.

## Session and context

| Need | API | Boundary |
| --- | --- | --- |
| launch or attach | `Solver/Meshing/PureMeshing/PrePost.from_install()`, `from_connection()`, `from_pim()`, `from_container()` | prefer these over legacy `launch_fluent()`/`connect_to_fluent()` for new code |
| attach cleanup | `from_connection(...)` plus `connect_to_fluent(cleanup_on_exit=...)` | `from_connection()` does not own the process by default; `exit()`/GC behavior differs from launched sessions |
| context-local settings | `using(session)` | contextvar-scoped; top-level settings outside the context are inactive unless `settings_source=` binds a source |
| launch-time properties | `resilient_mode`/`resilient_config`, container/PIM options, `cleanup_on_exit` | cannot be retrofitted to an attached session; launch a new session or use manual recovery |
| meshing transition | `switch_to_solver()` | the meshing object is unusable afterward; verify `session_status` and use the returned solver; a two-dimensional session may expose the method but reject the call |
| return transition | `switch_to_meshing()` | only when the live API and installed documentation expose it; a class attribute alone is not proof; the local baseline raised a runtime error requiring a later product |
| 2D meshing | `switch_to_solver()` | a live probe raised `RuntimeError: menu not found`; treat that as a rejected transition, not as a solver session |
| beta workflow | `enable_beta_features()` | required before a beta-only workflow; otherwise `BetaFeaturesNotEnabled` |
| interactive UI | `ansys.fluent.core.ui.ui(settings)` | web/inline UI is not the same as the launch `ui_mode`; not a substitute for headless evidence |

Declare session ownership (`owned` or `attached`) and exit permission before any operation. A GC exit is not a cleanup proof; record the observed terminal state.

## Settings, state and units

| Need | API | Boundary |
| --- | --- | --- |
| read/write | `get_state()`, `set_state()`, `state_with_units()` | prefer `set_state()`; direct leaf assignment is deprecated |
| typed value | `as_quantity()`, `Quantity` | `set_state()` accepts a quantity or the value/unit pair |
| activity | `is_active()`, `is_read_only()`, `get_active_child_names()`, `get_active_command_names()` | probe before writing; an inactive object is not a zero |
| metadata | `default()`, `default_value()`, `allowed_values()`, `min()`, `max()`, `get_attr()`, `get_attrs()` | `None` means no current metadata, not an empty allowed list |
| discovery | `child_names`, `get_object_names()`, `get_size()`, `command_names`, `arguments` | live state outranks a copied schema |
| exposure | `settings.set_exposure_level(...)` | settings root only, session-scoped; hidden objects raise `AttributeError` |
| units | settings default to SI; `TUI`/Scheme evaluate in current Fluent units | convert before comparing; record the conversion and descriptor |

`VariableCatalog` supplies field/descriptor names for field requests, reductions and report definitions. A display name is not a variable name; resolve it live and record both.

## Fields and solution variables

`fields.field_data` is surface-centric and read-only. `fields.solution_variable_data` is zone-centric and supports reads and writes; a write is a solver mutation and needs explicit authorization. `fields.solution_variable_info` describes zones and variables but does not supply values.

| Need | API | Boundary |
| --- | --- | --- |
| field inventory | `field_data.scalar_fields()`, `vector_fields()`, `surfaces()`, `allowed_values()`, `range()` | one real request is still needed; a list is not a sample |
| surface request | `ScalarFieldDataRequest`, `VectorFieldDataRequest`, `SurfaceFieldDataRequest` | request only declared surfaces; `get_field_data(request)` returns a mapping keyed by surface, and each value must be checked for `.size`; `node_value`/`boundary_value` change meaning |
| pathlines | `PathlinesFieldDataRequest` | one unique `field_name` per batch; seed surfaces must exist |
| batching | `new_batch()`, `add_requests(...).get_response()`, `get_field_data(request)` | batch related surfaces/fields; release arrays before the next batch |
| streaming | `field_data_streaming.register_callback(...)`, `start(...)`, `stop()` | meshing mode only; a live probe with a geometry import produced callbacks, `start` set `is_streaming=True`, and `stop()` returned it to false; solution-mode calls may return empty data |
| zone arrays | `solution_variable_data.get_data(variable_name, zone_names, domain_name)`, `set_data(...)`, `create_empty_array(...)` | explicit domain and zone names; `get_data` returns a `Data` object with `.domain`, `.zone_names` and `.data` (not a bare array); write requires authorization and readback |
| zone metadata | `solution_variable_info.get_zones_info()`, `get_variables_info(...)` | `solution_variables` is a list of names; obtain per-variable metadata with `info[name]` (`.dimension`, `.field_type`), not by reading `.name` on each string; not a field sample |
| reduction | `fields.reduction.<operation>(...)` or `functional.<operation>(...)` | declare expression, locations and `Weight`; not every location type is allowed |
| expressions | `ExpressionBuilder`/`ExpressionBuilder.reductions` | building a string is not evaluation; evaluate with a live named expression or reduction |

Reduction names include `area`, `area_average`, `area_integral`, `volume`, `volume_average`, `volume_integral`, `centroid`, `force`, `pressure_force`, `viscous_force`, `moment`, `count`, `count_if`, `minimum`, `maximum`, `mass_average`, `mass_integral`, `mass_flow_average`, `mass_flow_average_absolute`, `mass_flow_integral`, `sum`, `sum_if`. `Weight` values are `Area`, `Volume`, `Mass`, `MassFlowRate`, `AbsMassFlowRate`. Volume and mass-flow reductions cannot use arbitrary user-created surfaces as locations; use boundaries/face zones.

Missing data may return an empty array with a warning. Check shape/size and warning state; never convert absence to `0`. Multiphase fields require a `phase-N:` prefix. Deprecated `add_*`/`get_*` methods and `new_transaction()` are not evidence routes; use the request/batch APIs.

## Events, monitors and run control

| Need | API | Boundary |
| --- | --- | --- |
| iteration/state callback | `events.register_callback(SolverEvent..., callback)` | callback runs with the session as first argument; may run on a worker thread |
| meshing events | `events.register_callback(MeshingEvent..., callback)` | meshing-only event set; do not mix with solver events |
| callback payload | `IterationEndedEventInfo.index`, `CaseLoadedEventInfo.index`, `DataLoadedEventInfo.index`, `SolutionInitializedEventInfo` | event index is not a convergence verdict |
| callback lifetime | `unregister_callback()` | a callback may hold the solver; nested iteration needs the hold released |
| monitor inventory | `settings.solution.monitor.report_plots()`, `monitors.get_monitor_set_names()`, `get_monitor_set_prop(...)` | `report_plots()` lists active definitions; after initialization/iteration the monitor object exposes sets; an empty name list means no monitor definitions or data (`monitors_unavailable`), not zero |
| monitor data | `monitors.get_monitor_set_data(name)` | names may appear after initialization, but data can be empty until the first iteration; run a bounded segment before reading. Returns `[x, results]`; streamed rows may duplicate, dedupe by iteration |
| interrupt | `settings.solution.run_calculation.interrupt()` | later `iterate()` continues the in-memory solution; no implicit re-initialization |
| callback cost | callback body | keep it light; long CPU work blocks the event/grpc stream, and UI updates need thread-safe dispatch |

A monitor tail or an event callback proves that data arrived. It does not prove convergence, conservation or a completed run.

## Offline readers and expressions

`ansys.fluent.core.offline` exposes `CaseFile`, `DataFile` and `ExpressionBuilder` on capable installs. The older `file_reader` examples may be absent; probe the actual module and record the route.

| Need | API | Boundary |
| --- | --- | --- |
| case metadata | `CaseFile(case_file_name=..., project_file_name=...)` | exactly one of case/project; FLPRJ uses `project_file_name` |
| case facts | `precision()`, `num_dimensions()`, `input_parameters()`, `output_parameters()`, `iter_count()`, `rp_vars()`, `config_vars()`, `get_mesh()` | metadata only; no reduction or solve |
| mesh facts | `get_surface_ids()`, `get_surface_names()`, `get_surface_locs()`, `get_connectivity()`, `get_vertices()`, `get_mesh_type()` | HDF5 mesh path; may lack centroids/normals |
| data facts | `DataFile(...)`, `variables()`, `get_phases()`, `get_face_variables()`, `get_cell_variables()` | pair with the case; phase names are explicit |
| offline field | `FileSession.read_case()`, `read_data()`, `fields.field_data.get_field_data(request)` | only `Vertices`/`FacesConnectivity` surface data; the request returns a mapping keyed by surface; `node_value`/`boundary_value` may be ignored |
| missing offline field | empty array plus warning | check `.size` and warning; never write zero |
| offline graphics | `Graphics(session=file_session)` | optional package only; never required and never a substitute for source-field evidence |
| expression build | `ExpressionBuilder.literal/locations/quantity/raw/variable/render/parse/variables`; `reductions.<op>(...)` | building/parsing is offline; evaluation needs a live session |
| local study | `LocalParametricStudy(case_filepath, base_design_point_name=...)`; `add_design_point`, `design_point`, `run_in_fluent` | `run_in_fluent` launches real solves; authorize it as a study |

`FileSession` is a facade over offline field data, not a live solver. It cannot create surfaces, run reports or guarantee reductions. `CaseFile`/`DataFile` may expose parameters and variables that `FileSession` does not, and vice versa; probe both when metadata matters.

## Case snapshots

| Need | API | Boundary |
| --- | --- | --- |
| capture | `CaseSnapshot.from_session(session).save(path)`; `close()` | writes a new case file; choose a new path and record size/hash |
| apply | `CaseSnapshot.from_file(path).apply_to(session, include_mesh=True)` | replaces the current case and mesh; validates dimension/version and zone names; referenced UDF/profile files are not copied; re-read every affected setting after apply |

A live probe confirmed that apply reloaded the case and restored a solver setting changed after capture. Apply is a case replacement, not a numeric recovery step.

## Journal, legacy interfaces and logging

| Need | API | Boundary |
| --- | --- | --- |
| Python journal | `session.journal.start(file_name)`, `stop()` | start creates or overwrites; choose a new path or verify content before starting |
| journal coverage | recorded settings/workflow/preference/TUI calls | queries, Scheme calls and some GUI actions are not recorded; the journal is not the event log |
| TUI-to-Python | launch with `journal_file_names=...` and `topy=True`/`topy="name.py"` | conversion is launch-time; inspect the generated file before reuse |
| RPVars | `rp_vars(name[, value])`, `rp_vars.create(name, value, var_type)` | low-level values; type/name errors are explicit, not silently defaulted |
| Scheme/TUI | `scheme.exec/string_eval/eval`, `tui...`, `execute_tui(...)` | bypasses Python journal and static validation; compatibility only, record the bypass |
| diagnostics | `ansys.fluent.core.diagnostics.logger.enable()`, `set_global_level()`, `get_logger()` | logging is evidence context, not a gate verdict |

Legacy interfaces are not a shortcut around a failed settings probe. Use them only when the installed API requires it, and record why the normal route was unavailable.

## Resilient mode

Resilient mode is a **launch-time** property. It is available for launched solver sessions, not an attached connection, meshing session or REST session.

| Need | API | Boundary |
| --- | --- | --- |
| enable | `resilient_mode` or `resilient_config` on a launch/factory call | cannot be added after attach; use manual checkpoints instead |
| config | `ResilientConfig(auto_checkpoint, auto_rollback, journal_max_ops, checkpoint, pool)` | typed configs; flat ad-hoc keys are adapter-specific |
| checkpoint policy | `CheckpointConfig(directory, keep_last, include_data)` | container checkpoint dirs must exist; host paths do not work inside a container |
| standby pool | `PoolConfig(size, launch_kwargs, launcher)` | `size` includes the active session; failover needs a compatible launcher |
| control | `solver.resilient.checkpoint/rollback/undo/redo/on_event/wait_for_standbys/disable` | undo covers settings writes only; whole-tree writes and in-flight calls may not replay |
| state | `last_outcome.rolled_back`, `active_session`, `pool.standbys`, `checkpoints`, `journal.to_script()` | field reads after failover use `active_session`; checkpoints are recovery state, not gate evidence |
| events | `CHECKPOINT`, `ROLLBACK`, `UNDO`, `REDO`, `FAILOVER` via `on_event` | event delivery is not a guarantee that the failed operation completed |
| standby wait | `wait_for_standbys(timeout=None) -> bool` | official return is a readiness boolean; `auto-resync`/`ready_for_failover` are wrapper extensions, not official API |

A successful checkpoint, rollback or failover restores state; it does not make a failed gate pass. Record before/after values, the checkpoint identity and the invalidated gates.

## Live-probe observations

These are capability outcomes from the local baseline, not universal product rules. Re-probe before relying on a transition or optional package.

- Two-dimensional meshing exposed `switch_to_solver()` but the call raised `RuntimeError: menu not found`; no solver session was produced.
- A solver session exposed `switch_to_meshing()` but the call raised a runtime error requiring a later product; class-attribute presence was not sufficient.
- `CaseSnapshot.apply_to(include_mesh=True)` reloaded the case and restored a solver setting that had been changed after capture.
- `solution_variable_data.set_data()` on a cell-zone `SV_T` array was read back with zero maximum difference; this is a real mutation and needs authorization.
- Meshing `field_data_streaming.start()`/`stop()` worked around a geometry import and produced indexed field callbacks; streaming is not a solver-mode route.
- `journal_file_names` with `topy` wrote a Python file whose body called `execute_tui` for the recorded TUI command.
- The optional `ansys.fluent.visualization` package installed but failed to import because `_get_active_session` was missing from the installed core; do not auto-install this route, probe import, and keep it unavailable when it fails.
- On the installed baseline, coupled pseudo-time formulation is `settings.solution.methods.pseudo_time_method.formulation.coupled_solver` (value `"global-time-step"`, not `coupled_implicit`), and the scale factor is `settings.solution.run_calculation.pseudo_time_settings.time_step_method.time_step_size_scale_factor` (not `time_scale_factor`).
- `settings.solution.methods.discretization_scheme["pressure"]` requires lowercase enum strings: `("second-order", "standard", "presto!", "linear", "body-force-weighted")`; uppercase `"PRESTO!"` raises `Value is not allowed`.
- On the installed baseline `solver.fields.reduction` has no `mass_flow_rate` method; compute boundary mass flow via `settings.results.report.fluxes.mass_flow(zones=[...], write_to_file=True, file_name=...)`.
- On the installed baseline, `solver.fields.field_data` (`ScalarFieldDataRequest(surfaces=[...])`) rejects fluid cell-zone names and accepts only face/surface zone names; use `solution_variable_data` for volumetric cell-zone arrays.
- Species transport (`species-transport`) on the installed baseline: assigning a list to `mixture.species.volumetric_species` raises Scheme `CAR: invalid argument [1]: wrong type [not a pair]`; use `omp_platform.species_and_offline.configure_two_species_mixture()` (TUI `define/materials/change-create`, then `volume-weighted-mixing-law` + disable auto-enabled energy). Pressure outlets use `outlet.species.backflow_species_mass_fraction[sp]`, not `species_mass_fraction`.
- Discretization & surface integrals on the installed baseline: `discretization_scheme` is a dict-like `flobject`—use `set_discretization_schemes()` / `discretization_scheme.set_state({...})` rather than attribute assignment. `results.report.surface_integrals.*` prints to console and returns `None`; never subscript its return value (use `compute_boundary_flux`, `report_definitions`, or `scheme.eval`).
- Cross-mesh interpolation & internal cavities: `tui.file.interpolate.read_data("ok", str(ip_path))` (via `read_interpolation_strict()`) requires `"ok"` overwrite confirmation and must fail loudly rather than silently falling back to a cold solve. Internal subtracted nozzle stubs create enclosed void regions (`fluid`, `fluid_1`, ...) in Fluent Meshing—mark them `dead` via `objects/volumetric-regions/change-type` and exclude tiny nozzle stub walls from macro prism layers.
- Before batch Fluent launches on Windows, run `omp_platform.species_and_offline.check_local_flexnet_daemon()` (`lmstat` ~5 s) to verify `ansyslmd: UP`, and clean stale `cleanup-fluent-*.bat` files only for your own fresh work directory.

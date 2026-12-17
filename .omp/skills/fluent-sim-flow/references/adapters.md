# Capability adapters and tool routing

Owns capability-to-route selection without hardcoding product versions, install paths, tool counts, or package pins. Match tools by semantics, not copied names.

## Discovery protocol

1. Read project instructions / external adapters before the first call.
2. Record an inventory per route in `run.json.adapters`: `inventory_kind` (`mcp-tools-list` | `client-capabilities` | `offline-reader`), `inventory_utc`, non-empty `inventory_names`, optional `inventory_sha256`, and a non-empty run-relative `probe_evidence` file. An import name alone is never an inventory.
3. Treat tool annotations as hints only: verify whether a tool launches sessions, spawns child processes, or writes files before calling it.
4. Probe each capability with one cheap real call; keep five evidence levels separate: **dependency resolved → import succeeded → session established → result finite → physics validated**.

## Evidence cost ladder

Choose the cheapest route that can close the declared gate; escalate only when its capability or evidence ceiling is insufficient.

| Need | First probe | Next | Never |
| --- | --- | --- | --- |
| setup or metadata | `CaseFile`/`DataFile`, `inspect_saved_case` | live settings inventory | load a full case just to read metadata |
| field names or ranges | `CaseFile`/`FileSession`, `list_fields` | live `field_data` | pull a full array for metadata |
| surface sample | `get_field_data` or `FileSession` bounded sample | live `field_data` | return an unbounded full array |
| weighted average or integral | `compute_field_reduction` with expression, location and weight | solver-native report | treat a sample as a reduction |
| zone array read or write | `solution_variable_data` with explicit domain and zones | authorized `run_code` | write without authorization or readback |
| conservation | Flux Report | DPF surface-flux | a field sample or unqualified surface integral |
| monitor or event | `get_monitors` with iteration dedupe | event callback | treat a tail or callback as convergence |
| offline metadata | `CaseFile`/`DataFile` | `FileSession` | invent data when the reader lacks a capability |

## Route matrix

| Capability | Preferred route | Fallback | Conclusion ceiling |
| --- | --- | --- | --- |
| session context or launch | project MCP or client `from_*`/`using(session)` | none for settings writes | launch-time properties cannot be retrofitted; no case change |
| live solver control | project MCP or client session API | none for mutation/solve | live gates `BLOCKED` without session |
| zone field read/write (SVAR) | `solution_variable_data` with explicit domain/zones | authorized `run_code` | write is a solver mutation; readback required |
| expression build/evaluate | `ExpressionBuilder` + live named expression/reduction | `run_code` on a documented expression | a built string is not an evaluated value |
| live field sample & reduction | `get_field_data` / `compute_field_reduction` | `inspect_saved_case` (ranges/samples) or DPF | listed field + finite sample; reduction needs declared weighting |
| live monitors & run control | `get_monitors` / `interrupt_solver` | offline `audit_monitor_out` | monitor tail is not convergence; interrupt is not a solve result |
| event callbacks | client events API | `get_monitors` polling | callback is a notification, not a verdict |
| API discovery | `search_api` → `probe_path` / `describe_path` | `find_api` catalog only when explicitly enabled | candidate paths; live probe still required |
| settings metadata & exposure | `settings_outline` / `set_exposure_level` | `probe_path` + `get_help` | metadata only; exposure is session-scoped |
| legacy TUI/Scheme/RPVars | documented client interface | none for new work | bypasses journal/static validation; compatibility only |
| diagnostics logging | client diagnostics logger | run transcript | logging is context, not a gate |
| PIM/container/file transfer | client launch/transfer strategy | local owned session | connectivity only; no solve proof |
| setup snapshot, journal & resilient recovery | `case_snapshot` / `journal_control` / `resilient_control` | explicit checkpoint files + `run_code` | apply replaces the case; checkpoint is not a gate `PASS` |
| meshing workflow status/transition | `meshing_status` / `switch_to_solver` | `switch_to_meshing` only when live API/docs expose it | meshing object is unusable after switch; 2D meshing cannot switch; task state is not mesh quality |
| parametric study inspection | `describe_parametric_study` | `run_code` + `probe_path` | read-only view; mutations need validation |
| offline case/data metadata | `CaseFile`/`DataFile`, `inspect_saved_case` (`FileSession`) | `audit_mesh_h5` / DPF | read-only facts; no solve/write |
| surface/field extraction | live solver report or field request | `inspect_saved_case` (listed fields/vertices) | listed field + finite sample only |
| surface average / non-conserved integral | solver-native report or Surface Integral | DPF only if same selection & reduction | `UNKNOWN` when reduction/geometry absent |
| conserved flow rate & balance | solver-native Flux Report (signed set + denominator) | Surface Integral (disclosed lower precision); equivalent DPF | never from single-sided set or unqualified fallback |
| case/mesh comparison | isolated-session comparison tool | two sequential owned sessions | setup/result diff, not physics verdict |
| compatibility qualification | compatibility report + exercised route | direct version & session probes | runtime qualification only; never official support |
| Workbench control plane | status tool or client launch/connect | none | connectivity, version & cleanup only |
| offline result reading | DPF client & server (explicit config) | none | read-only facts with cleanup proof |
| offline HDF5 mesh/BOI audit | `audit_mesh_h5` (or `h5py`) | read-only solver check | zones/ctypes/BOI density; never replaces live quality |
| saved-field figure | `python -m omp_platform.render.figure_composer` (2D), `render_xy_plot` (XY), `render_case_figure` (3D/stack/mesh) | solver screenshot only for live view claims | receipt + visual inspection; renderer recorded |

## Companion tools

Use discovered tools with these semantics instead of rebuilding them (live schema governs signatures):

| Semantics | Typical name | Boundary |
| --- | --- | --- |
| compatibility report | `compatibility_report` | reports fields; does not exercise a route |
| API search | `search_api` | candidate paths only; semantic mode needs `nltk` |
| settings metadata | `settings_outline` / `set_exposure_level` | active children/commands and exposure; no case change |
| field sample | `get_field_data` | bounded samples + finite stats; never a full array |
| field reduction | `compute_field_reduction` | declared expression/location/weight; not a flux report |
| live monitor tail | `get_monitors` | safe during solve; tail alone is not convergence |
| solve interrupt | `interrupt_solver` | bypasses the operation guard; later `iterate()` resumes |
| offline saved-case inspection | `inspect_saved_case` | child `FileSession`; no license; inputs unchanged |
| case snapshot | `case_snapshot` | capture writes a case; apply replaces the current case |
| session journal | `journal_control` | writes a Python journal; refuses existing file by default |
| resilient control | `resilient_control` | checkpoint/rollback/undo/redo; launch-time only, `connect_kwargs` works only when the client itself launches |
| meshing workflow status | `meshing_status` | workflow/task inventory only |
| meshing→solver switch | `switch_to_solver` | meshing object is unusable after switch; 2D meshing cannot switch; `switch_to_meshing` only when exposed |
| parametric study view | `describe_parametric_study` | read-only; mutations stay on `run_code` |
| isolated comparison | `compare_files` | two sequential sessions with cleanup proof |
| surface integral | `compute_surface_integral` | pre-probes activity; per-surface values + net |
| boundary flux report | `compute_boundary_flux` | double-precision native flux report |
| flux-balance arithmetic | `compute_flux_balance` | pure arithmetic; no solver provenance |
| offline DPF probe | `dpf_probe_results` | child process; input & cleanup evidence |
| offline HDF5 mesh audit | `audit_mesh_h5` | zero-Fluent read-only `h5py` audit |
| Workbench status | `workbench_status` | version/read-only query + cleanup; no solve |
| host-side 3D/stack/mesh figure | `render_case_figure` | child process; not 2D contour or solver screenshot |
| host-side XY/2D curve | `render_xy_plot` | receipt only; semantic inspection remains manual |
| gas operating-point conversion | `convert_operating_point` | offline normal/actual state & Re/Ma cross-check |
| STEP geometry preflight | `audit_step_geometry` | offline header/unit/watertight check & optional ASCII clean |
| order-of-magnitude physics oracle | `physics_oracle_check` | offline Haaland/continuity/wall-band sanity; ceiling `EVIDENCE-COMPLETE` |
| CFD/API pitfalls lookup | `query_pitfalls` | offline symptom or snippet match against known traps |
| host memory/commit/disk preflight | `preflight_resources` | offline RAM/commit/disk headroom estimate before launch |
| transcript & stability guard | `autopilot_evaluate` | offline residual/stall/divergence parser & bounded next plan |
| physical monitor drift audit | `audit_monitor_out` | offline tail-window relative drift & peak-to-peak check |
| field-vs-CFD alignment & error | `validate_vs_field` | offline CSV alignment, MAE/RMSE/MAPE & optional comparison plot |
| area-weighted wall `y+` audit | `audit_yplus_distribution` | offline area-weighted band fractions & treatment parity |
| 3-grid GCI & OAT sensitivity | `compute_gci_sensitivity` | offline Richardson/GCI arithmetic or parameter sensitivity rank |
| rendered figure vision critic | `audit_figure_vision` | offline blank/DPI/colormap/clipping/facet receipt & PNG check |

## Live solver & session lifecycle

- Declare ownership (`owned` vs `attached`); disconnect attached sessions without exit unless authorized.
- Comparisons must return per-session cleanup proofs (missing proof → error/block, or `UNKNOWN` in `resource_status.json`); never run two comparisons concurrently without measured headroom, and never use a comparison as Compatibility closure cleanup evidence.
- **Timeout/cancellation**: inspect `session_status` first. `operation=<name> state=running` means in flight (even if `connected=false` during `connect`); all other solver calls return `operation_in_progress` immediately (non-queuing; `validate_code` stays static). `state=finished` reports `status`, `error_code`, and `receipt=` (`receipts/<utc>-<seq>-<tool>.json` under connect `cwd` or temp `omp-pyfluent-mcp-<pid>/receipts/`). `solver_status` now also reports `actual_iteration`/`requested_iterations`; after an interrupt, use `actual_iteration` or the monitor tail, not the requested count.
- **Live concurrency**: `get_monitors` and `interrupt_solver` are deliberately allowed while a solve runs; `get_field_data`, `compute_field_reduction`, `case_snapshot`, `journal_control`, `resilient_control` and `switch_to_solver` are lifecycle-guarded and return `operation_in_progress` instead of queueing. A snapshot apply replaces the case, so checkpoint or snapshot first; a resilient checkpoint is recovery state, not a gate verdict.
- **Callbacks**: event callbacks may run on a worker thread and may hold the solver; keep them light, dispatch UI work thread-safely, and release holds before nested iteration. Monitor streams may repeat rows; dedupe by iteration.
- **Resilient and switch**: resilient configuration is launch-time; an attached session cannot be retrofitted. `switch_to_solver` makes the meshing object unusable; 2D meshing cannot switch; use `switch_to_meshing` only when the live API and documentation expose it. Verify `session_status` after either transition.
- Cleanup failure blocks delivery; never kill unrelated processes by name; never log server-info credentials; pin product version explicitly in multi-install hosts.

## Offline file reader (no solver)

Treat capabilities as discovered, not guaranteed. Probe `ansys.fluent.core.offline.CaseFile`/`DataFile`/`ExpressionBuilder` and `ansys.fluent.core.execution.session.file.FileSession` separately: the legacy `file_reader` examples may be absent, and neither class implies the other's capability.
- `CaseFile` exposes precision, dimensions, parameters, RPVars/config vars and mesh question-methods; `DataFile` exposes variables and face/cell field data; FLPRJ selects `project_file_name`, not a separate project class.
- `FileSession` is a session facade over `fields.field_data`/`field_info`; it supports surface `Vertices`/`FacesConnectivity`, may ignore `node_value`/`boundary_value`, and may return an empty array with a warning for missing data. Check size and warning; never write zero.
- Multiphase offline fields require a `phase-N:` prefix. Deprecated `add_*`/`get_*` and `new_transaction()` are not evidence routes.
- `ExpressionBuilder` builds/parses expressions and reductions offline; evaluation needs a live session. Optional `Graphics(session=file_session)` is an adapter, not a default dependency.
- Probe by introspection + one real read; unlisted fields are absent, never zero. Verify input size/hash unchanged; record probed capabilities as `inventory_kind: offline-reader`.
- Without reduction/centroid/normal support, leave conservation/area-weighted gates `UNKNOWN` until live solver or DPF supplies them.

## Structured integrals & conservation

- **Discovery**: `surface_discovery.complete` decides whether `unknown_surface` is authoritative; missing/empty rows are `result_incomplete`. `domain` is required unless complete discovery lists exactly one domain (`get_allowed_values` on `current_domain`/`domain`); multiple/empty/truncated returns `domain_required`; `mixture` is never assumed.
- **Boundary flux (`compute_boundary_flux`)**: `prefer_file=False` reads `flux_stdout` (no `file_name`); `prefer_file=True` uses temp `file_name` (`flux_file`) and unlinks it. Both return `precision="double"`, omit inactive `domain=`/`physics=`/`boundaries=`/`current_domain=`, and yield `accuracy: flux-report` + `record` (`reported_net`, `recomputed_net`, `net_difference`). Save under the run dir; Conservation PASS requires `surfaces[].source` matching that saved receipt. Surface Integrals remain a disclosed lower-precision fallback ([Surface Integration](https://ansyshelp.ansys.com/public/Views/Secured/corp/en/flu_ug/flu_ug_SurfaceIntegration.html)).
- **Flux balance (`compute_flux_balance`)**: pure arithmetic; `relative_imbalance` is `null` without a denominator or on `single_sided` sets (map directly to schema `relative`). Copy `record` into `derived/fluxes.json` (`net_difference = reported_net - recomputed_net`; do not flip legacy `reported_net_delta`), add `metric_id`/`flux_set`/`relative_criterion_id`/`location`, and copy `accuracy` from the saved flux-report or DPF `surface-flux` receipt (`flux.operator == result.mass_flow_rate`, `flux.total_kg_s`).

## Offline DPF, Compatibility report & Workbench

- **DPF**: record client version, server version/mode, explicit server config/Ansys root, and shutdown cleanup. Pair `.cas.h5`/`.dat.h5` explicitly, cross-check one value against Fluent before batching, and verify unchanged inputs. `surface-flux` handles one zone at a time (unweighted signed per-face sum).
- **Compatibility report**: read `verdict`, `official_support`, `runtime_compatibility`, `runtime_line`, and `mutations_allowed` together. Unresolved schema/SP stays `UNKNOWN` (never inferred or copied across fields); map `schema_service_pack`, `schema_service_pack_source`, and `schema_service_pack_evidence` together. Profile manifest `source.ansys_root` is authoritative (mismatched env root → `ansys-root-profile-mismatch`; multiple unbound roots → ambiguous). Report alone never replaces exercised Compatibility closure evidence.
- **Workbench**: status tool proves server startup, versions, one read-only query, and cleanup only — never project update, meshing, or solve.

## Renderers, errors & missing capabilities

- **Renderers**: route 2D contours/vectors/streamlines to `python -m omp_platform.render.figure_composer`, XY curves to `render_xy_plot`, 3D/stack/mesh to `render_case_figure` (`references/visualization.md`), and live-view claims to solver screenshots. Receipts prove export/extent only; Figure/table integrity requires recorded visual inspection.
- **Structured errors**: `references/recovery.md` owns the authoritative error-class table and recovery actions.
- **Absent capability**: use an equivalent supported route or keep the gate `UNKNOWN`/`BLOCKED` — never weaken criteria or substitute placeholders.

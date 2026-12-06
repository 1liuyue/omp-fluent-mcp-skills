# PyFluent MCP compatibility companion

> New to this repository? Start with the root [README.md](../README.md) for prerequisites, environment setup, MCP client configuration, and the reproducible live smoke test.

Project-owned companion for the official `ansys-fluent-mcp`. It does not modify Ansys or `site-packages` source files.

## Supported installation line

- Python 3.12–3.14
- `ansys-fluent-mcp >=0.11,<0.12`
- `ansys-fluent-core >=0.43,<0.46`

`ansys-fluent-mcp 0.11.0` lifted the old `ansys-units==0.15` pin, so `ansys-fluent-core 0.45.0` + `ansys-units 0.16.0` is verified on the local Fluent 2024 R2 SP0 profile (`verify-profile-live`). Note that `core 0.45.0` emits `PyFluentDeprecationWarning` on direct leaf assignments (`#5643`).

Local Fluent 2024 R2 SP0 is below the official PyFluent SP05 support floor. Without a validated local profile, official support is `unsupported`. A matching read-only profile is reported as `degraded` on `current-experimental-profile` with mutations denied. After a discovered, validated, read-back, and restored live mutation passes, the same degraded line reports `verified-mutations` and permits controlled writes; official support remains `unsupported`, and every write still requires live discovery and readback.

## Added behavior

- `compatibility_report`: no-Fluent environment report covering Fluent/SP, PyFluent, MCP, units and generated schema/SP.
- `find_api`: the unlabeled merged catalog is fail-closed by default. Explicit advisory enablement labels every candidate with grounding policy; a `MemoryError` opens a per-process circuit breaker so the index is not rebuilt blindly.
- `list_fields`: preserves the upstream result when populated, then falls back to the Core 0.43+ public `solver.fields.field_data.scalar_fields()` / `vector_fields()` facade.
- `get_targeted_context`: isolates each requested path so one inactive object is returned as `active_status[path] = false` with `path_errors`, rather than aborting unrelated live-path results.
- `validate_code`: retries semantic validation after stripping terminal `.set_state(...)` / `.get_state()` operations; the underlying settings path remains subject to the official catalog check.
- `probe_path`: isolates every requested path; inactive and missing paths no longer abort unrelated results.
- `find_api` / `find_named_object`: advertise success-list or structured-error unions so FastMCP error payloads satisfy the output schema.
- `validate_code`: when the offline SP0 catalog misses a dynamic NamedObject path, a connected session may accept it only after the exact live instance path is proven present and active; `.value` wrappers may fall back to their live parent leaf. Inactive or missing paths remain rejected.
- replacement `compare_files`: explicit `product_version`, `no_gui`, one core by default, sequential sessions, and no unsupported `lightweight_setup` argument. Each of the two owned sessions returns its own `cleanup` record; a `disconnect` timeout or failure is reported (`compare-cleanup-unconfirmed`) and never swallowed, and `status="ok"` requires both cleanups to be proven.
- `compute_surface_integral`: wraps supported Fluent surface-integral commands (`area_weighted_avg`, `mass_weighted_avg`, `mass_flow_rate`, `volume_flow_rate`, `vertex_avg`, `facet_max`, `facet_min`, `facet_avg`, `integral`) and returns named values plus units. The generated call is passed through the backend `validate_code` seam before execution; a rejection or validator failure stops before `run_code`. Every requested surface must appear as a parsed row: an empty report, a zero-row report, or a missing row returns `result_incomplete` (with `requested_surfaces` / `reported_surfaces` / `missing_surfaces`) and never `ok`.
- `compute_flux_balance`: recomputes signed net and keeps Fluent's reported `Net` row separate. A relative imbalance is only produced against an explicitly declared denominator; there is no implicit default.
- `compute_boundary_flux` (supports `flux_type` in `mass_flow`, `heat_transfer`, `heat_transfer_sensible`, `radiation_heat_transfer`, `electric_current`) and `compute_surface_integral` accept optional `receipt_run_dir` (an existing authorized run containing `run.json`). A successful measurement is written to a new `receipts/*.json` file and the result names it in `receipt`, relative to the run directory. Without this argument neither tool writes a host-side measurement receipt. `compute_boundary_flux` never passes `physics=` (which triggers `eval: unbound variable pm/boundaries` on v242 SP0 build 10192), and both tools omit `domain`/`current_domain` from the solver call when the live solver reports that argument as inactive (`is_active=false`, single-phase).
- `dpf_probe_results`: offline saved-result probe via the dedicated `.venv-dpf` interpreter (explicit InProcessServer v242 pairing, self-released server). Supports optional `phase` (multiphase) and `time_set` (`-1` for last transient set). Returns mesh/result summary plus one finite field sample with units. Never routes through `run_code`.
- `workbench_status`: launches its own headless Workbench server in the dedicated `.venv-workbench` interpreter, reports server/framework versions, and proves cleanup.
- `render_xy_plot`: matplotlib (Agg) plot rendering via the main interpreter — the visualization-capability substitute (`ansys-fluent-visualization` is not installed in `.venv`; offline plots use `render_xy_plot` / `render_case_figure`). The legacy `x/y/out_png` single-line call is preserved; the new `series` call renders multiple series with explicit provenance, legend labels and `line`/`scatter` semantics (default scatter), inverted Y axes, and PNG/PDF/SVG output.
- `render_case_figure`: offline contour/vector/mesh rendering from a saved case/data pair through the project worker and PyVista; no Fluent session or license. Writes scene files, manifests, receipts and figures into `out_dir`.
- `audit_mesh_h5`: read-only zero-license HDF5 `.msh.h5` / `.cas.h5` mesh auditor via `h5py` (extracts boundary zones excluding interior, cell zone names, garbled CAD name detection, recursive `ctype` cell counts/percentages, node bounding box, and optional spatial BOI density ratios).
- `omp_platform` offline L0–L4b SOP companion tools (`sop_tools.py`): zero-Fluent pure-Python operators for operating-point conversion (`convert_operating_point`), STEP preflight & ASCII cleaning (`audit_step_geometry`), order-of-magnitude physics oracle (`physics_oracle_check`), pitfalls lookup (`query_pitfalls`), Windows RAM/Commit/disk preflight (`preflight_resources`), transcript residual/stall autopilot guard (`autopilot_evaluate`), `.out` monitor stability audit (`audit_monitor_out`), measured-vs-CFD CSV validation (`validate_vs_field`), area-weighted `y+` band audit (`audit_yplus_distribution`), 3-grid GCI & OAT sensitivity (`compute_gci_sensitivity`), and rendered PNG/receipt vision critic (`audit_figure_vision`).
- Meshing static contracts (`contracts/`) & transcript diagnostics (`diagnostics.py`): block `BoundingBoxObject.SizeRelativeLength='no'/False` on `Create Local Refinement Regions` (`boi_size_relative_length_no`), warn on unprobed `VolumeFillControls.BufferLayers` (`meshing_buffer_layers_unprobed`) and `modify_mesh_refinement` task confusion (`meshing_modify_refinement_trap`), and parse `stair-stepping`, BOI missing-`Labels`, and failed Watertight task updates.
- `search_api`: offline/live API-tree search via `ansys.fluent.core.search` with `semantic`, `wildcard` and `whole_word` modes. `auto` falls back to wildcard with `degraded_reason` when `nltk` is absent; `semantic` returns `semantic_search_unavailable` with the install hint.
- `settings_outline` / `set_exposure_level`: active children/commands, exposure level, defaults, min/max, allowed values and units for settings paths; the setter changes session-scoped API visibility only.
- `get_field_data` / `compute_field_reduction`: bounded scalar/vector samples with finite statistics and declared field reductions (`area`, `area_average`, `area_integral`, `sum`, `sum_if`, `minimum`, `maximum`, `mass_average`, `mass_flow_average`, `mass_flow_integral`, `volume`, `volume_average`, `volume_integral`, `force`, `pressure_force`, `viscous_force`, `moment`, `centroid`, `count`, `count_if`). `sample_limit` must be 1–256; full arrays are never returned; missing data is `field_data_unavailable`, never zero. `get_field_data` preflights host memory (`OMP_PYFLUENT_FIELD_MIN_FREE_BYTES`, default 1 GiB) and returns `insufficient_memory` before asking Fluent to materialize a large field.
- `solver_status`: now includes `actual_iteration`, `requested_iterations` and `iteration_source` (`scheme`/`monitor`/`unavailable`). After an interrupt, use `actual_iteration` or the monitor tail, not the requested count.
- `get_monitors` / `interrupt_solver`: monitor tails with finite/min/max and non-finite counts, safe while a solve is running; before initialization/iteration, `get_monitors` returns `monitors_unavailable` with `initialized:false`. `interrupt_solver` bypasses the operation guard and returns the iteration before/after.
- `inspect_saved_case`: offline `FileSession` child-process inspection of a `.cas.h5`/`.dat.h5` pair (surfaces, field lists, ranges, bounded samples); accepts common aliases such as `pressure`→`SV_P` and returns `requested_field`/`resolved_field`. Case-only returns `data_loaded:false` with no field metadata; use `audit_mesh_h5` for mesh-only facts. Verifies inputs unchanged and never launches Fluent.
- `case_snapshot`: capture the current setup to a new case file or apply a saved `CaseSnapshot` to the current solver; `apply` replaces the case (and mesh unless `include_mesh=false`).
- `journal_control`: start/stop/status for the session Python journal; refuses an existing file unless `overwrite=true` and reports size/SHA-256 on stop.
- `resilient_control` and `connect_kwargs` (`resilient_mode`, `resilient_checkpoint_dir`, `resilient_keep_last`, `resilient_include_data`, `resilient_pool_size`, `resilient_auto_checkpoint`, `resilient_auto_rollback`, `resilient_journal_max_ops`, `resilient_pool_launch_kwargs`): status (including `enabled`, `standby_count`, `failover_active`, `journal_ops`), checkpoint, rollback, undo, redo, wait_for_standbys, events (with UTC timestamps), journal export (`action="journal"`), and disable. A failed enable disconnects and returns `resilient_enable_failed`; it never silently continues without resilient mode. `status()` surfaces sanitized `cortex_pid` and `FluentConnection._error_state` without exposing secrets, and `disconnect()` handles `UnsupportedRemoteFluentInstance` on remote sessions.
- `meshing_status` / `switch_to_solver`: open meshing workflow type, task names, compound child tasks (`include_children=True`), fallback raw `workflow.TaskObject` discovery for Fault-tolerant workflows, and bounded task state; `switch_to_solver` adopts the returned solver and is irreversible for the meshing object.
- `describe_parametric_study`: read-only `settings.parametric_studies` view of studies, design points, current design point, optional `include_inputs` and `include_outputs`; no study yet returns `initialized:false`, an explicitly requested missing study returns `parametric_study_unavailable`; mutations stay on `run_code` + `validate_code`.
- **v2 Modular Architecture & Innovations**:
  - Decomposed `CompatPyFluentBackend` into four collaborator mixins (`_backend_settings.py`, `_backend_fields.py`, `_backend_resilience.py`, `_backend_meshing.py`), centralized private upstream hooks in `_upstream_bridge.py` (`verify_upstream_contracts()`), and redirected `api_help` JSON caching to a writable workspace-local directory.
  - Zero-Fluent lightweight companion server `omp-cfd-toolkit-mcp` (`toolkit_server.py`) plus high-cohesion compound dispatchers (`cfd_preflight`, `cfd_audit_run`, `cfd_audit_figure`) and persistent warm stdio worker pool (`_worker_pool.py`, `_workers/persistent_loop.py`) for `viz` / `plot` / `dpf`.
  - Phase-scoped dynamic toolsets (`set_workflow_phase(phase="all"|"frame"|"mesh"|"solve"|"post"|"audit")`) that physically hide mutating solver tools during read-only phases, MCP Resources (`fluent://session/monitors/tail`, `fluent://pitfalls/catalog`, `fluent://workflow/phase`, `cfd://...`), and `apply_cfd_transaction` (5-gate atomic validate → checkpoint/snapshot → apply → bounded verify with `Context.report_progress` → commit/auto-rollback with explicit `data_restored` disclosure).
- `case_snapshot` capture and `journal_control` start reject paths containing `%` with `invalid_fluent_path`; `run_code` applies the same guard to `parametric_studies.initialize` (literal project path or current case basename), because Fluent expands `%` as a format specifier.
- New structured error codes include `invalid_fluent_path`, `insufficient_memory`, `unknown_field`, `unknown_surface`, `unknown_monitor_set`, `field_data_unavailable`, `field_reduction_failed`, `monitors_unavailable`, `interrupt_unavailable`, `interrupt_failed`, `semantic_search_unavailable`, `exposure_level_unsupported`, `snapshot_output_exists`, `snapshot_incompatible`, `snapshot_zone_mismatch`, `snapshot_failed`, `journal_exists`, `journal_already_active`, `journal_not_active`, `resilient_not_enabled`, `resilient_enable_failed`, `resilient_control_failed`, `not_meshing_session`, `switch_to_solver_failed`, `parametric_study_unavailable`, and `file_session_failed`.
- official tool surface remains available; `tools/list` is authoritative (tracked in `.omp/runtime/pyfluent-profiles/v242-sp0/expected-tools.json`, synced via `scripts/verify_workspace.py --sync-tools`, and mapped in `docs/operations/tool-dependency-graph.json`).

## Install

```powershell
.venv\Scripts\python.exe -m pip install --no-deps -e mcp-compat
```

The project MCP configs register only `pyfluent-compat`. The official MCP package is still a library dependency; the separate `pyfluent` and `pyfluent-legacy` endpoints are not registered.

## Offline compatibility probe

```powershell
.venv\Scripts\omp-pyfluent-compat.exe `
  --ansys-root "D:\Program Files\ANSYS Inc\v242" `
  --profile-manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json"
```

Exit code `0` means the current line is officially supported. Exit code `2` covers degraded and unsupported verdicts; inspect `reasons` and `runtime_line`. Use `--legacy-verified` only to report an independently verified legacy route; it does not launch or register that endpoint.

Static profile validation:

```powershell
.venv\Scripts\omp-pyfluent-compat.exe verify-profile `
  --manifest ".omp\runtime\pyfluent-profiles\v242-sp0\profile-manifest.json" `
  --ansys-root "D:\Program Files\ANSYS Inc\v242" `
  --report "runs\profile-verification.json"
```

Exit code `0` here means the install matches the recorded fingerprint. The JSON `status` is `EVIDENCE-COMPLETE`, and `limitations` is copied from the manifest. That is not a gate `PASS` and not the official-support verdict from the offline probe above.

Live compatibility closure (licensed; launches two serial owned sessions, initializes and runs the requested bounded iterations):

```powershell
.venv\Scripts\omp-pyfluent-compat.exe verify-profile-live `
  --mesh "<official-small-mesh.msh.h5>" `
  --run-dir "projects/<slug>/runs/profile-live-<UTC>" `
  --iterations 5 `
  --report "projects/<slug>/runs/profile-live-<UTC>/report.json"
```

The JSON `status` is `EVIDENCE-COMPLETE` when the verbosity restore and the reloaded pressure range agree. That is not a gate `PASS`.

## Capability matrix

Branch evidence is derived from a live probe dump, never hand-written:

```powershell
.venv\Scripts\omp-pyfluent-compat.exe capability-matrix `
  --probe "projects/<slug>/runs/sp0-capability-<UTC>/combined-probe.json" `
  --base "projects/<slug>/runs/sp0-capability-<UTC>/capability-matrix.json" `
  --report "projects/<slug>/runs/sp0-capability-<UTC>/capability-matrix.json"
```

A portable branch is `PASS` only when the setting changed on readback and the revert restored the original value. Other statuses:

| Status | Meaning |
|---|---|
| `PASS` | enable + readback + clean recovery, evidenced |
| `PASS-SIDE-EFFECT` | setting toggles as reported, but the revert left other state changed; the evidence names the drift |
| `INTERFACE-VERIFIED` | path and allowed values exist; model not enabled |
| `FAIL` | attempted and rejected, readback unchanged, or recovery failed |
| `UNKNOWN` | not attempted; never a silent pass |

Structured report tools fail closed before touching the solver:

| Error code | Cause |
|---|---|
| `inactive_path` | report command inactive, usually because case data is not loaded |
| `unknown_surface` | surface name proven absent before execution by a complete name discovery |
| `result_incomplete` | the solver report is empty, parses to zero rows, or lacks a parsed row for a requested surface; `requested_surfaces`, `reported_surfaces` and `missing_surfaces` plus the parse `evidence` are returned and `status` is never `ok` — an incomplete parse is never mislabelled `unknown_surface` |
| `path_probe_failed` | command/active-status discovery failed or returned no state; solver execution is skipped |
| `validation_failed` / `validation_unavailable` | the generated call failed the backend `validate_code` seam, or the backend has no such seam; `run_code` is never called |
| `domain_required` / `unknown_domain` | `domain` was omitted when `domain` is active and discovery does not show exactly one domain, or the explicit domain is absent from a complete list. `mixture` is not assumed (when `domain` is inactive on single-phase cases, `domain` may be omitted) |
| `invalid_arguments` | unsupported operation or empty surface or zone list |
| `invalid_denominator` | flux-balance denominator unknown, `reference` without a positive finite `reference_value`, or `reference_value` with another denominator |
| `invalid_flux_value` | a supplied boundary flux is not a finite number |

## Behavior boundaries

**Conservation denominator contract.** `compute_flux_balance` never invents a normalisation denominator. Without an explicit `denominator` it returns only the signed `net` (plus `reported_net`, `reported_net_delta`, `units`) and reports `denominator=null`, `relative_imbalance=null`, `relative_imbalance_status=suppressed-denominator-not-declared`. Declared denominators are `total-inflow`, `total-outflow`, `gross-flow`, `smallest-boundary` and `reference` (`reference` requires a positive finite `reference_value`). A single-sided balance (`single_sided=true`: no inflow, no outflow, or only zero fluxes) never produces a relative imbalance even with a declared denominator (`suppressed-single-sided`), because such a ratio cannot serve as a conservation criterion. Every response carries `sign_convention`, `denominator_mode`, `denominator_terms` and an auditable `denominator_definition`, so the口径 used for a percentage is always restated next to the number.

**Surface discovery and result completeness.** Upstream `get_command_arguments` slices `allowed_values` to 25 entries, so that list is only trusted as complete when it is shorter than the cap (or when the untruncated `get_allowed_values` seam answers). Names missing from a possibly truncated list are never rejected up-front. After execution, every requested surface must have a parsed result row regardless of discovery status; empty, zero-row or missing-row stdout returns `result_incomplete`, never `ok` or a fabricated `unknown_surface`. Surface names containing brackets remain valid data rows; only true header, separator-rule and unit lines are excluded from parsing.

**Installation root contract.** `compatibility_report` resolves exactly one install root, in this order: an explicit `ansys_root` argument (highest priority, but when a profile is configured it must resolve the same as the manifest's `source.ansys_root` — the comparison folds Windows case and separators — otherwise the tool fails closed with `ansys-root-profile-mismatch`); the configured profile manifest's `source.ansys_root` when no explicit root is passed (a missing, unreadable, or root-less manifest is a structured `profile_configuration_error` carrying a `reason` of `manifest-missing` / `manifest-unreadable` / `manifest-missing-ansys-root`); otherwise a single valid `AWP_ROOT*` environment variable. Several `AWP_ROOT*` variables without a profile fail closed with `ambiguous-ansys-root` listing the candidates — the lexicographically largest is never picked. The compatibility report and the profile gate therefore describe the same install, and error payloads carry only root paths and `AWP_ROOT*` candidates, never other environment values.

**Compare lifecycle.** `compare_files` launches two owned Fluent sessions and returns one `sessions[]` record per file: `launched`, `read_ok`, `snapshot_summary` and a `cleanup` proof (`status` = `confirmed` / `timeout` / `error` / `still-connected` / `unverified` / `not-started`, plus `verified_by`). `status="ok"` is impossible unless both cleanups are proven; otherwise the tool returns `compare-cleanup-unconfirmed` (or `compare-launch-failed` / `compare-read-failed` / `compare-snapshot-failed`) and keeps the completed snapshot summaries plus `partial_result` so nothing already computed is lost. If the first session fails, the second is not started and its record says `not-started`.

**Tool annotations.** Behavior hints for the companion tools come from the public `tool_annotations_for` extension point (`pyfluent_mcp_compat.annotations`), never from the installed package map: `compatibility_report`, `compute_flux_balance`, `audit_mesh_h5`, `convert_operating_point`, `physics_oracle_check`, `query_pitfalls`, `preflight_resources`, `autopilot_evaluate`, `audit_monitor_out`, `audit_yplus_distribution`, `compute_gci_sensitivity`, and `audit_figure_vision` are read-only and idempotent (`READ_ONLY`); `compare_files`, `compute_surface_integral`, and `compute_boundary_flux` are not read-only and not idempotent (`SESSION_OR_PROCESS`: they launch sessions or drive the solver); `dpf_probe_results`, `workbench_status`, `render_xy_plot`, `render_case_figure`, `audit_step_geometry`, and `validate_vs_field` are not read-only, destructive, and not idempotent (`WRITES_OUTPUT`: they create/overwrite output files and/or spawn child processes). Session-launching and output-writing tools are `idempotentHint=False` because repeating them allocates new sessions, license slots, and output files — blind retry is not safe. Each tool description states its side effects. Treat a missing or read-only annotation as a claim to verify, not as proof. Companion error payloads include `error_class` (`configuration`, `precondition`, `probe`, `output`, `integrity`, `unavailable`).

**Schema service pack provenance.** `compatibility_report` reports `schema_service_pack_source` (`generated-tree` or `unavailable`) and `schema_service_pack_evidence`. `schema_service_pack` is non-null only when the generated tree's own `fluent_version.py` carries it. A profile manifest's installation service pack is never copied onto the schema; the installation pack remains `fluent_service_pack`. A missing schema service pack stays `null` and is never guessed from a directory name.

The peripheral tools (`dpf_probe_results`, `workbench_status`, `render_xy_plot`, `render_case_figure`) run bounded standalone scripts as subprocesses of their own dedicated interpreters — never cross-environment imports. Interpreters are configured via `OMP_PYFLUENT_DPF_PYTHON`, `OMP_PYFLUENT_WORKBENCH_PYTHON`, `OMP_PYFLUENT_PLOT_PYTHON` and `OMP_PYFLUENT_VIZ_PYTHON` (defaults to the server's own interpreter); a missing interpreter fails closed with `environment_not_configured` / `interpreter_missing`. DPF and Workbench child payloads must report `cleanup.ok`; DPF additionally requires `inputs_unchanged=true`. Figure and XY tools verify their output files and non-blank rendering receipts instead.

**XY plot contract.** The `render_xy_plot` handler signature is the public MCP schema: legacy `x`/`y`/`out_png` remain, and `series`, `x_units`, `y_units`, `x_definition`, `y_definition`, `invert_y`, `formats` and `source_run_dir` are optional. `series` is mutually exclusive with top-level `x`/`y`; both together return `invalid_arguments`. Each series declares `source` (provenance text or a run-relative `.csv`/`.json` data file resolved against `source_run_dir`), `label` (legend) and `kind` (`line` connects points only when the caller asserts a known contour order; `scatter` is the default for multi-valued geometry). Overlaid series require explicit axis `x_units`/`y_units` and every series unit must be compatible with its axis, otherwise `incompatible_units`; a repeated-x line records a `line_series_repeated_x` warning. `formats` accepts `png`, `pdf` and `svg` and `invert_y` renders a descending Y limit pair. The receipt keeps every legacy metric and adds `mode` (`legacy`/`series`), `axes` (`label`/`units`/`definition`/`inverted` per axis), `series` (`source`/`label`/`kind`/`point_count`/units/data limits — never the raw arrays) and `files` (absolute path and bytes per format). `out_png` is the PNG path in legacy mode and the output base path in series mode. Geometry source paths stay run-relative in the receipt; a receipt proves the export, not the meaning of the data, so the figure still needs `inspected: true` semantic review.

`compatibility_report` treats configured `PYFLUENT_CODEGEN_OUTDIR` as authoritative. A missing configured tree returns `generated-root-not-found`; it is never silently replaced by the installed package schema. When the tree carries no `fluent_version.py`, the report gives the directory version and leaves the schema service pack unknown even if a verified profile records an installation service pack.

The executable profile is enforced, not just reported. `connect` returns `profile_missing`, `profile_unreadable`, `profile_configuration_error`, or `profile_stale` for missing, malformed, incomplete, unsigned, tampered, or runtime-mismatched configured profiles. Compatibility discovery rechecks the same recorded hashes before allowing mutations. `OMP_PYFLUENT_ALLOW_STALE_PROFILE=1` is the explicit reviewed override.

**Installation identity.** An explicit `ansys_root` is accepted only when it matches the configured profile manifest's `source.ansys_root`. With a profile and no explicit root, that manifest root is authoritative. Without a profile, exactly one `AWP_ROOTnnn` may supply the default; multiple configured installations return `ambiguous-ansys-root` instead of selecting the lexicographically newest one.

Species and multiphase are not reversible by toggling in v242 SP0: enabling species moves the fluid-zone material to `mixture-template` and reverting reassigns `air`; enabling VOF also rewrites discretization. Recovery is a case reload, which the matrix records as `PASS` with `"recovery": "case reload"`.

## Catalog policy

The official merged `api_objects.json` has no reliable Fluent-version label, so `find_api` is disabled by default. A generated external catalog is enabled when `FLUIDS_MCP_API_OBJECTS_PATH` exists and `OMP_PYFLUENT_CATALOG_VERSION` matches the live Fluent version; every result still requires a live probe before mutation. Set `OMP_PYFLUENT_ENABLE_MERGED_CATALOG=1` only to allow advisory search over an unlabeled or mismatched catalog.

For an SP0 profile, set `PYFLUENT_USE_RUNTIME_PYTHON_CLASSES=1`, point `PYFLUENT_CODEGEN_OUTDIR` at a stable external generated tree, and set `OMP_PYFLUENT_PROFILE_MANIFEST` to its validated manifest. Do not point persistent MCP configuration at an expendable `runs/` directory. The project configs provide these values for `pyfluent-compat`.

Every mutation still follows:

```text
find candidate → probe live path → check active/writable/allowed values → validate → execute → read back
```

## Tests

```powershell
$env:PYTHONPATH = "src"
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

Tests cover profile verification/fingerprints, compatibility verdicts and service-pack provenance, catalog routing, structured reports, the explicit flux-balance denominator contract (undeclared, single-sided and every declared denominator), the `validate_code` seam before solver execution, truncated surface discovery versus truly unknown names, sequential session residency, compare cleanup proof and cleanup failure, server tool registration, and companion tool annotations. The live verifier separately launches Fluent and requires a license.

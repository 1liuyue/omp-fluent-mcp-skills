# PyFluent v242 API Boundaries & Verified Quirks

Probe the live session instead of copying paths from other releases. A missing attribute or empty array is a capability gap, never zero.

## Session, Settings & Units
- Prefer `Solver/Meshing/PrePost.from_install()` / `from_connection()` over legacy `launch_fluent()` when scripting. Use `PrePost` for physically read-only live inspection.
- Use `get_state()`, `set_state()`, and `state_with_units()` (avoid deprecated direct leaf assignment). Probe `is_active()`, `allowed_values()`, `get_active_child_names()`, and `get_active_command_names()` before writing.
- Settings API defaults to SI; TUI/Scheme commands evaluate in current Fluent display units. Convert explicitly before comparing.
- `resilient_mode` / `resilient_config` and `cleanup_on_exit` are **launch-time** properties and cannot be retrofitted onto an attached session.
- `CaseSnapshot.apply_to()` replaces the current case (and mesh unless `include_mesh=False`); it does not copy `.dat.h5` fields or external UDF/profile files. Re-read affected settings after apply.

## FieldData vs SolutionVariableData (SVAR)
- **`fields.field_data`** (surface-centric, read-only): use `ScalarFieldDataRequest` / `VectorFieldDataRequest` / `SurfaceFieldDataRequest` with `new_batch()`. On v242, `field_data` rejects fluid cell-zone names and accepts **face/surface zones only**.
- **`fields.solution_variable_data`** (zone-centric, read/write): use `get_data(variable_name, zone_names, domain_name)` for volumetric cell arrays; `set_data(...)` is a solver mutation requiring checkpoint + readback (`max_abs_diff == 0`).
- **`fields.reduction`**: supports `area`, `area_average`, `area_integral`, `volume_*`, `force`, `mass_flow_average`, etc., with explicit `Weight`. Volume and mass-flow reductions require boundary/face zones (not arbitrary user surfaces).
- Missing or inactive fields may return an empty array with a warning; always check `.size` and never turn absence into `0`. Multiphase fields require a `phase-N:` prefix.

## Offline Readers (Zero Fluent License)
- `CaseFile(case_file_name=...)` / `DataFile(...)` read precision, dimensions, `rp_vars`, parameters, mesh connectivity, and variable lists in milliseconds.
- `FileSession` (used by `inspect_saved_case`) exposes surface vertices/connectivity and scalar/vector arrays, but has no settings tree, no `session.scheme`, and cannot create new surfaces or guarantee reductions.

## Verified Ansys 2024 R2 (v242 SP0) Live Quirks
- **Coupled pseudo-time path**: formulation is `settings.solution.methods.pseudo_time_method.formulation.coupled_solver` (value `"global-time-step"`, not `coupled_implicit`); scale factor is `settings.solution.run_calculation.pseudo_time_settings.time_step_method.time_step_size_scale_factor`.
- **Pressure discretization enums**: `settings.solution.methods.discretization_scheme["pressure"]` requires **lowercase** strings (`"second-order"`, `"standard"`, `"presto!"`, `"linear"`, `"body-force-weighted"`). Uppercase `"PRESTO!"` fails. Use `discretization_scheme.set_state({...})` rather than attribute assignment.
- **Mass flow rate**: `solver.fields.reduction` lacks `mass_flow_rate` on v242; use `compute_boundary_flux` / `compute_flux_balance` (backed by `settings.results.report.fluxes.mass_flow`).
- **Surface integral reports**: `settings.results.report.surface_integrals.*` prints to console and returns `None`; never subscript its return value (use `compute_surface_integral`, `report_definitions`, or file export).
- **Species transport**: assigning a Python list to `mixture.species.volumetric_species` raises a Scheme `CAR` error on v242; configure via TUI `define/materials/change-create` and re-check energy/zone material afterward. Pressure outlets use `outlet.species.backflow_species_mass_fraction[sp]`.
- **2D meshing & `switch_to_meshing`**: 2D meshing rejects `switch_to_solver()` (`RuntimeError: menu not found`); `switch_to_meshing()` is unsupported on v242.
- **Optional `ansys.fluent.visualization`**: incompatible with `ansys-fluent-core >= 0.43` (missing `_get_active_session`); use `render_case_figure` (PyVista/VTK) instead.
- **Paths with `%`**: Fluent expands `%` as a format specifier (`invalid_fluent_path`); never place cases or journals in paths containing `%`.

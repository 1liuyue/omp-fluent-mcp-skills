# Physics and study branches

Read only the active branch during Frame and Baseline. These are deltas to the common sequence, not solver defaults.

## Transient

Record physical duration, Δt, inner-iteration cap, data/checkpoint frequency, startup exclusion, sampling window and phase/time alignment. Verify inner convergence, conservation including accumulation, time-step independence when quantitative results are claimed, and stationarity/uncertainty for statistics. Periodic behavior needs cycle-to-cycle criteria, not only a flat mean.

## Compressible and energy

Record equation of state, reference/operating pressure, total versus static quantities, temperature units, energy sources and material-property dependence. Conservation includes mass and energy with a declared sign convention; pressure comparisons state gauge/absolute and static/total. Check the Mach-number regime and outlet/backflow assumptions before interpreting pressure loss. Disabling the energy model collapses its state to `{"enabled": False}`; re-enabling restores child defaults, so snapshot dependent settings and re-read them rather than assuming the old values persist.

## Viscous and wall treatment

Read `model`, then probe the children whose activity changes with that choice: `options.corner_flow_correction`, `k_omega_model`, `k_epsilon_model`, and `production_kato_launder_enabled`. Use live `is_active()`/`allowed_values()` before writing; a child that is inactive is absent, not a zero. Record the near-wall treatment, first-layer basis and wall-function assumptions before a wall-resolution claim.

## Species, combustion and radiation

Inventory species order, mixture properties, reactions, inlet composition basis, source terms, radiation model/bands and wall emissivity. Conservation is per element/species where meaningful plus total mass and energy. Verify bounded mass fractions and reaction/source balance; a missing species field is not zero. Combustion convergence needs heat-release/temperature and species monitors in addition to flow residuals.

Species `model.option` values include `off`, `species-transport`, `non-premixed-combustion`, `premixed-combustion`, `partially-premixed-combustion` and `pdf-transport`; activation reveals mixture/material/reaction/expert state. Radiation `model` values include `none`, `p1`, `s2s`, `discrete-ordinates` and `monte-carlo`; selecting Monte Carlo reveals `monte_carlo`, `multiband` and `solve_frequency.iteration_interval`. Probe the live allowed values instead of hard-coding a model name.

Enabling a species or transport model can rewrite the mixture and zone-material assignment, and can change discretization state. Snapshot affected paths and zone materials before and after. Toggling the model off does not restore the original mixture or schemes; recover by reloading the saved case.

### Trace-species & micro-nozzle dilution

- **CAD & meshing (internal floating nozzle cavity)**: Model small internal injection nozzles (e.g., Ø9–10 mm inside a multi-meter duct/stack) by subtracting a short floating cylindrical cavity directly from the fluid domain—no external supply pipe needed. Assign lateral + bottom faces as wall (`wall1` or merged `wall`) and the downstream flat disk as `velocity-inlet` (`Normal to Boundary`). Apply ~1 mm local face sizing on nozzle faces, grow boundary layers on **main walls only** (`GrowOn = selected-labels`, skipping micro-nozzle walls to avoid negative volumes/low OQ), and mark any separate internal void region `dead` in Fluent Meshing.
- **Precision, species order & zone material**: Always use double precision (`3ddp`) for ppm-level (`1e-6`) dilution. Place the bulk carrier species (`smoke`/`air`) **LAST** in the mixture list (e.g. `(sf6 smoke)`, never `(smoke sf6)`) so the trace species is solved directly instead of via `1 - Y_carrier` subtraction. After enabling Species Transport, explicitly re-verify and record the fluid-zone material (do not leave Fluent's default `air` when flue gas / `smoke` is specified).
- **BCs & solver selection**: Specify actual hydraulic diameter `D_h` on both main inlet and micro-nozzle (avoid leaving Fluent's default `Viscosity Ratio = 10` on millimeter nozzles), and explicitly set outlet backflow species to pure carrier (`Y_tracer = 0`, never leave default `Y_carrier = 0`). Prefer steady `Coupled + Pseudo-Time` with `Second Order` pressure when RAM permits; fall back to `SIMPLEC` only when memory-bound (e.g. >5M cells), and expect several thousand iterations.
- **Convergence gate**: Never declare a tracer dilution solve converged solely on an iteration cap or flat residual tail. Require: (1) global and downstream cross-section tracer mass conservation (`< 0.1%–0.5%` using exact meshed nozzle area), (2) zero negative `Y_tracer` cells, and (3) stabilized downstream cross-section mean/RSD monitors.

## Multiphase

Record Eulerian/Lagrangian formulation, phases, primary phase, interaction laws, diameter/distribution, injection definitions and phase-specific BCs. Balance each phase with interphase transfer and accumulation made explicit. Metrics name the phase and location. Transient averaging and statistical sufficiency often apply even when the carrier appears steady.

Enabling a multiphase model can also edit discretization and add material properties. Treat it as a setup replacement: snapshot all affected paths before the change, and recover by reloading the original case rather than by setting the model back to its off state. For the discrete phase model, `virtual_mass_factor` is inactive until `virtual_mass_force.enabled` is true; read the default after enabling instead of assuming it.

## Rotating, sliding, periodic and moving/deforming mesh

Record coordinate frames, rotation rates/directions, stationary/rotating interfaces, pitch/periodicity, mesh-motion law and the time-step relation to motion. Report absolute versus relative velocity and stationary versus rotating-frame pressure/work consistently. Recheck interfaces and topology after mesh motion or remeshing; monitor torque, power and periodicity where relevant.

## Porous media, fans, heat exchangers and source terms

Record source law, coordinate direction, coefficients, units, reference velocity and active zone. Conservation includes the source contribution. Pressure-drop or heat-transfer comparisons use the same source-law convention and sampling locations. Never infer coefficients from a filename or geometry label.

## UDFs and expressions

Treat source code or binary, compiler, architecture, hook path, parameters and loaded state as inputs. Preserve logs and checksums. Confirm every hook is active after loading and that units and parallel behavior match the target run. A successful compile is not proof the UDF executed; verify a controlled output or field effect.

## Parameter and operating-point study

Freeze a study manifest before child runs:

- common input lineage, physics, numerics and initialization/continuation policy;
- independent variables, units, allowed range and design points;
- outputs and identical extraction definitions;
- failure policy, resource schedule and child-run isolation;
- whether a point resumes from another point or starts independently.

A failed point remains failed; it is not silently omitted from trends. Compare only after every child has its own gate report.

When the client's parametric interface is used, preserve this mechanical sequence:

0. call `describe_parametric_study` to inventory studies, design points and the current point; no study yet returns `status:"ok", initialized:false`, while an explicitly requested missing study returns `parametric_study_unavailable`;
1. initialize the parametric study from the accepted baseline; a project path inherits the case basename, so a `%` or other Fluent format specifier in the case filename can make the generated study directory invalid — use a sanitized case copy or rename before initialize;
2. update and read back the current design point before cloning it;
3. create each declared design point with explicit input values and units;
4. run the declared per-point or global update through the installed client's documented interface, inside the resource schedule;
5. store each point's solver status, gate report, outputs and failure independently;
6. save or archive the project only to the study run directory, then verify the manifest maps every declared point to evidence.

Use the project's selected and version-qualified parametric route. This skill prefers the maintained core-client interface for new work, but a standalone parametric package is permitted when the installed version's official documentation and project instructions select it; do not label that package deprecated without version-specific evidence. An offline/local `LocalParametricStudy(case_filepath, base_design_point_name=...)` route exposes `add_design_point`, `design_point` and `run_in_fluent`; `run_in_fluent` launches real solves, so it is a study child with its own authorization and resource schedule. Any parametric update can launch real solves and therefore requires solve authorization, per-point stopping limits and measured resource headroom.

## Grid and time-step studies

Use a declared refinement family and target metrics. Keep non-refinement settings fixed, record actual cell count/quality/Δt and solve every child to comparable convergence. Non-monotonic behavior is a result. Apply Richardson extrapolation or GCI only when refinement ratios, asymptotic behavior and method assumptions are satisfied.

## Offline case/data readers

Record reader/client/server versions, case/data pairing, result set, zone/phase labels, field location and interpolation/reconstruction. Probe `ansys.fluent.core.offline.CaseFile`/`DataFile`/`ExpressionBuilder` and `FileSession` separately; the legacy `file_reader` example path may be absent, and a class that exists may still lack a requested capability.

Case/project files use `CaseFile(case_file_name=..., project_file_name=...)`; FLPRJ is selected by `project_file_name`, not a separate project class. `CaseFile` supplies precision, dimensions, parameters, RPVars/config vars and mesh question-methods; `DataFile` supplies variables and face/cell field data. `FileSession` is the session facade for `fields.field_data`/`field_info`; it supports `Vertices`/`FacesConnectivity` surface data, may ignore `node_value`/`boundary_value`, and may return an empty array with a warning for missing data. Check size and warning; never write zero. Multiphase fields require a `phase-N:` prefix. `ExpressionBuilder` can build/parse expressions and reduction strings offline, but evaluation needs a live session. Optional `Graphics(session=file_session)` is an adapter, not a default dependency; the local baseline could install it but import failed with a missing `_get_active_session`, so probe import and record the route as unavailable.

Offline capability is layered:

- case metadata, surface names and ids, field lists, global ranges and vertices may be readable with no solver and no license checkout; `CaseFile`/`DataFile` and `inspect_saved_case` (`FileSession`) are separate probes and may expose different facts;
- face centroids, face normals, reduction operators, area-weighted averages, integrals, fluxes, statistics over several time sets and any write may be absent;
- probe one real object and enumerate fields before extraction; a missing field is absent for that result, not zero.

When the reader cannot supply a reduction, centroid or normal, do not compute an area-weighted average, integral or conservation balance from it. The relevant gate stays `UNKNOWN` until a live solver report or DPF reconstructs the same selection, weighting, units and reference. Validate one field against Fluent using identical entity, time, location, weighting, units and reference pressure before bulk extraction. Reader absence is not a physical zero or proof that a model was off.

### DPF route

- Client and server are two contracts. Record client version, server version and server mode.
- Declare the server configuration or context, the Ansys root used to bind the server, and the shutdown path explicitly. A client default may select a container or a different install.
- Pair the case and data files, verify matching stems and suffixes, and record result and mesh info before extracting.
- A surface-flux request handles one face zone at a time and returns a signed per-face sum without weighting or renormalization. Record zone, operator and sign.
- Extract one actual value and cross-check it before bulk extraction.
- Require input-unchanged evidence and cleanup evidence. A modified input or a failed cleanup blocks the run.
- Import success, server startup and a non-empty result list are not a finite result.

## Workbench control plane

A status or launch check proves connectivity, reported versions and cleanup only. It is not evidence of project update, mesh generation, solve or file transfer. Distinguish an owned launch from an attached connection; their exit semantics differ. Any write uses an authorized project copy, bounded operations and explicit logging. Close only the service this run owns.

## Multiphysics, FSI, Compressible & Acoustic Branches

- **CHT, multi-solid & shell conduction**: keep Settings API inputs in SI (K, W/m^2, Pa) even if display units were changed; slit dissimilar solid-solid interiors (`slit_interior_between_diff_solids()`); initialize before creating monitors on multi-layer `shell_conduction` sub-interfaces; close energy balance with `heat_transfer` flux receipts.
- **Intrinsic One-Way FSI (`linear-elasticity`)**: solve flow first, explicitly record `include_pop_in_fsi_force` (gauge vs absolute load), freeze flow/turbulence equations before structural iterations, and verify `total-displacement` readback.
- **Battery / electrochemistry / pure conduction**: disable unused flow/turbulence equations when flow is not solved, verify UDS/dual electrical conductivity assignments, and record voltage/current/heat-source balance.
- **Solidification / melting & axisymmetric swirl**: convert centerline `symmetry` zones to `axis`, probe material liquidus key spelling (`tliqidus`) before write, and stage steady conduction before transient melt-front advance with low latent-heat relaxation (`delh`).
- **Compressible density-based, dynamic/adaptive mesh & multiphase**: verify `operating_pressure` gauge/absolute semantics, adjust `courant_number` (density-based) rather than pressure-based URF, verify mesh skewness/negative volume after adaptation/remeshing, and run `initialize()` before `patch.calculate_patch` for VOF.
- **Periodic turbomachinery & DFT acoustics**: disable DFT windowing (`None`, not Hanning) for periodic blade-passing runs so tone amplitudes are not halved, sample integer cycles, and report azimuthal modal orders alongside `m = n*B + k*V`.
- **Parametric studies**: always pass absolute paths under the run directory to `export_design_table()` and project archive commands because design-point updates switch the solver working directory.

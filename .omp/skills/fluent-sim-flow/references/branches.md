# Physics and study branches

Read only the active branch during Frame and Baseline. These are deltas to the common sequence, not solver defaults.

## Transient

Record physical duration, Δt, inner-iteration cap, data/checkpoint frequency, startup exclusion, sampling window and phase/time alignment. Verify inner convergence, conservation including accumulation, time-step independence when quantitative results are claimed, and stationarity/uncertainty for statistics. Periodic behavior needs cycle-to-cycle criteria, not only a flat mean.

## Compressible and energy

Record equation of state, reference/operating pressure, total versus static quantities, temperature units, energy sources and material-property dependence. Conservation includes mass and energy with a declared sign convention; pressure comparisons state gauge/absolute and static/total. Check the Mach-number regime and outlet/backflow assumptions before interpreting pressure loss.

## Species, combustion and radiation

Inventory species order, mixture properties, reactions, inlet composition basis, source terms, radiation model/bands and wall emissivity. Conservation is per element/species where meaningful plus total mass and energy. Verify bounded mass fractions and reaction/source balance; a missing species field is not zero. Combustion convergence needs heat-release/temperature and species monitors in addition to flow residuals.

Enabling a species or transport model can rewrite the mixture and zone-material assignment, and can change discretization state. Snapshot affected paths and zone materials before and after. Toggling the model off does not restore the original mixture or schemes; recover by reloading the saved case.

## Multiphase

Record Eulerian/Lagrangian formulation, phases, primary phase, interaction laws, diameter/distribution, injection definitions and phase-specific BCs. Balance each phase with interphase transfer and accumulation made explicit. Metrics name the phase and location. Transient averaging and statistical sufficiency often apply even when the carrier appears steady.

Enabling a multiphase model can also edit discretization and add material properties. Treat it as a setup replacement: snapshot all affected paths before the change, and recover by reloading the original case rather than by setting the model back to its off state.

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

Use the project's selected and version-qualified parametric route. This skill prefers the maintained core-client interface for new work, but a standalone parametric package is permitted when the installed version's official documentation and project instructions select it; do not label that package deprecated without version-specific evidence. Any parametric update can launch real solves and therefore requires solve authorization, per-point stopping limits and measured resource headroom.

## Grid and time-step studies

Use a declared refinement family and target metrics. Keep non-refinement settings fixed, record actual cell count/quality/Δt and solve every child to comparable convergence. Non-monotonic behavior is a result. Apply Richardson extrapolation or GCI only when refinement ratios, asymptotic behavior and method assumptions are satisfied.

## Offline case/data readers

Record reader/client/server versions, case/data pairing, result set, zone/phase labels, field location and interpolation/reconstruction. Offline capability is layered:

- case metadata, surface names and ids, field lists, global ranges and vertices may be readable with no solver and no license checkout; `inspect_saved_case` is the standard `FileSession` route and returns bounded samples plus input hashes;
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

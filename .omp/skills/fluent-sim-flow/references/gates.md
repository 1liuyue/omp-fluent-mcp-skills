# Gate contract

Freeze gates, premises and thresholds in Frame. Each verdict names its premise, criterion, observation, reason, evidence path and timestamp. The `id` column is the machine contract parsed by `scripts/gate_table.py`; the display name is the human label used in `SKILL.md`.

## Core gates (always)

| ID | Gate | Premise ID | PASS criterion | Minimum evidence |
| --- | --- | --- | --- | --- |
| environment | Environment | always | target solver/version/patch and client are compatible; required capabilities are healthy; every adapter records an inventory (`inventory_kind`, `inventory_utc`, non-empty `inventory_names`, optional hash) backed by a non-empty `probe_evidence` receipt: an MCP route records `mcp-tools-list` from the live `tools/list`, a direct client or offline reader records `client-capabilities` or `offline-reader` as actually probed, and an import name never stands as an inventory; the inventory names the probed session, field/SVAR, offline-reader and units routes with their capability limits, `settings_source` and launch-time properties; the run records all four compatibility fields (`verdict`, `official_support`, `runtime_compatibility`, `runtime_line`), the solver schema version and service pack (`null` = UNKNOWN), the service-pack source and evidence whenever that value is known, and the profile fingerprint on a profile route; when either a live adapter route (`mcp-tools-list` or `client-capabilities`) exists or the selected mode necessarily runs a solver (`resume`, `fresh-solve`, or a solving `study` child), the run proves a session record and target-license checkout with `session_evidence` and `license_evidence`; only an all-offline, non-solving route may leave both null | `run.json.environment` + `run.json.adapters` + probe receipts; live adapter or solving mode additionally a session record and license probe |
| inputs | Inputs | always | intended source files are identified, non-empty and unchanged by this run; every input records `size` and `mtime_utc`; case/data pairing is justified | `run.json.inputs` metadata; `--check-inputs` recheck of size, mtime and hash |
| baseline_audit | Baseline audit | always | geometry/mesh scale, zones, models, materials, BCs, units, numerics, initialization/solution state, monitors, available fields, `field_route`, domain/zone identity, `settings_source` and offline-reader capability are inventoried from file or live state | `derived/baseline.json` + source transcript |
| delivery | Delivery | always | another operator can identify inputs, replay the authorized path and distinguish verified, documented and unverified claims | run record, event log, gate report, output manifest |

## Conditional gates

### Conservation

| ID | Gate | Premise ID | PASS criterion | Minimum evidence |
| --- | --- | --- | --- | --- |
| resource_capacity | Resource capacity | resource | measured host/solver/client headroom and a representative probe support the planned concurrency, data volume and checkpointing; every comparison or offline reader that starts additional sessions or processes is inside the license and memory budget, and at most one such action runs at a time unless measured headroom supports more; at least one positive memory, commit or disk abort threshold declares its units and action | `run.json.limits.abort` + `resource_status.json` + probe |
| compatibility_closure | Compatibility closure | compatibility | a pinned owned session completes handshake/tool discovery, load, live discovery, a validated reversible mutation, explicit initialize-or-resume, bounded solve, finite result extraction, new case/data save, reload, repeated extraction, input-integrity check and owned-session cleanup; official support is stated separately from runtime qualification and is never upgraded by this gate | environment block + adapter record + operation transcript + output pair metadata + reload evidence |
| mesh | Mesh | mesh | topology check has no fatal errors; positive volumes/areas; declared quality metrics meet predeclared solver/model limits; units and zone topology are credible; every declared local-size control is read back with its faces, size, units and growth, and a control whose zone is absent is listed as absent rather than counted as applied; a declared boundary layer records layer count, first-layer basis and stair-step count | `derived/mesh.json` + check transcript + quality summary + limits/source |
| initialization | Initialization | solver_run | a fresh run records method and timestamp; a resume proves existing solution state and records that initialization did not run | pre-solve status + event |
| convergence | Convergence | iteration_or_time_step | all solved equations satisfy declared residual behavior; every target monitor meets its stability rule after streamed rows are deduplicated by iteration; callbacks are not treated as convergence; no unresolved clipping, divergence or numerical limit invalidates the field | `derived/convergence_check.json` (`solve_outcome`) + `derived/series.json` + stopping rule + solver status |
| conservation | Conservation | conserved_transport | the signed balance over the declared flux set (all boundaries and sources, plus accumulation for a closed or transient domain) meets the declared tolerance; surface signs contain both inflow and outflow; `accuracy` is `flux-report` or `dpf-reconstruction` for PASS, and each `surfaces[].source` matches a saved flux-report or DPF surface-flux receipt; a `surface-integral` receipt may reach `EVIDENCE-COMPLETE` only when `precision_disclosure` is a non-empty string naming the lower-precision fallback and every `surfaces[].source` matches a saved `compute_surface_integral` receipt (it can never support PASS); `recomputed_net` equals the surface sum; `net_difference` equals reported minus recomputed net; `denominator.value` for `total-inflow`, `total-outflow`, `gross-flow` and `smallest-boundary` equals the value recomputed from the signed surfaces (`reference` stays an external scale); `relative` equals `abs(recomputed_net) / denominator.value`; and `relative_criterion_id` resolves to a criterion listed by this gate whose threshold passes; whether that tolerance is physically appropriate is never judged mechanically | `derived/fluxes.json` + criterion ids |
| wall_resolution | Wall resolution | near_wall_dependence | per-zone y+/y* or a model-specific metric lies in the declared treatment range, with area coverage disclosed; stair-step zones are excluded from covered area | `derived/wall_resolution.json` + model/range source |
| reference_consistency | Reference consistency | numerical_claim | one named registry entry governs each metric; source, location, units, averaging and conversion are fixed; TUI/Scheme values are converted from current Fluent units to the settings/report units, with the `VariableCatalog` descriptor recorded; every quoted error is recomputed from it | `run.json.references` + recomputation table |
| time_step_independence | Time-step independence | transient_quantitative | target metrics change within declared tolerances across a smaller Δt while spatial and numerical settings stay fixed | paired run records + comparison |
| statistical_stationarity | Statistical stationarity | statistic | startup is excluded by a declared test; sampling duration and effective samples support the claimed statistic | series history + window definition + uncertainty |
| grid_independence | Grid independence | discretization_claim | a declared mesh series changes target metrics within tolerance; topology, physics and numerics are comparable | mesh/run series + comparison, optionally GCI |
| cross_run_comparability | Cross-run comparability | multi_run | the shared contract is frozen; only declared independent variables differ; metrics use identical location, time, averaging and reference definitions | study manifest + per-run diffs + `run.json.comparisons` |
| figure_table_integrity | Figure/table integrity | figures | at least one figure or table is delivered, registered and inspected, and a table carries the same inspection record as a figure; every source resolves to a run artifact or an explicit input role; source data, selection, time/set, view, range, clipping, units and renderer are registered; geometry openings agree with the actual inlet/outlet topology and the camera does not collapse the displayed surfaces; every plotted line style has an in-figure meaning; the produced artifact is opened and checked for variable, units, geometry, legend and blank or corrupt rendering; displayed values rederive from source. Effective dpi is measured from pixels and placed size in the final docx/PDF, not from an export dpi argument; a PDF is regenerated and inspected after its source docx changes. A renderer receipt (bytes, pixels, ink fraction, axis limits) proves only non-blank export and axis extent, never semantic correctness | `outputs.json` figures block + derived source + receipt + effective-dpi report + final-page inspection |

### Tool-to-gate evidence (not gate definitions)

- `cfd_preflight(action="run_bundle")` writes `derived/preflight_bundle.json`; unresolved blockers prevent Inputs, Baseline audit, Mesh, Resource capacity and Delivery from becoming positive, attributed by each blocker's `gate` field.
- `get_monitors` feeds convergence evidence (`derived/monitors.json`); a monitor tail alone is not convergence. `convergence_verdict.py` adapts live and saved evidence through the same portable kernel; non-iterate numerics mutations reset the evidence cursor, and monitor drift is part of the Convergence verdict.
- L4a field validation and sensitivity artifacts feed Reference consistency / Delivery; `rollback_target: "L0"` requires rollback or a named `FAIL-ACCEPTED` decision.
- `render_case_figure` feeds Figure/table integrity only with unchanged source case/data size and mtime fingerprints; a mutation is an integrity failure, not a render receipt.
- `compose_publication_figure` feeds Figure/table integrity with journal audit arguments, real critic patches and per-round repair receipts; its mechanical result remains at most `EVIDENCE-COMPLETE`.

- `get_field_data` feeds baseline/wall/reference samples; a sample is not a reduction or an area-weighted average.
- `compute_field_reduction` feeds wall-resolution/reference evidence only with declared expression, location and weighting; it never replaces a flux-report/DPF conservation receipt.
- `inspect_saved_case` feeds baseline audit with read-only facts; no solve or write.
- `case_snapshot` / `journal_control` / `resilient_control` feed checkpoint and lineage evidence; they are not verdicts.
- `solution_variable_data` reads/writes zone arrays; a write is a mutation, needs separate authorization and a same-domain/zone readback.
- `CaseFile` / `DataFile` feed offline metadata only; they do not supply reductions, conservation or a solved field.
- Event callbacks and streamed monitors are notifications; deduplicate by iteration and never use them as a convergence or completion verdict.
- `switch_to_solver` is a session transition; `switch_to_meshing` is a separate transition only when the live API/docs expose it, and neither is a mesh-quality or solve result.
- `interrupt_solver` is a run-control event; it is not a convergence result.

## Premise detection

| Premise ID | Premise | Detect from |
| --- | --- | --- |
| resource | expensive live or file operation | a launch, load, solve, extraction, render, large file, or a comparison that starts extra sessions |
| compatibility | degraded or unsupported route qualification | a stated client-solver combination outside official support, or a pinned-profile qualification plan |
| mesh | mesh work | a mesh is generated, modified, validated, or used as solve input |
| solver_run | solver run | the authorized mode is `fresh-solve`, `resume`, or a solving child of `study` |
| iteration_or_time_step | iterations or time steps | a solve segment is planned or ran |
| conserved_transport | conserved transport | active equations, sources and boundary topology; closed domains still require accumulation and source balance |
| near_wall_dependence | near-wall dependence | an active turbulence or multiphase model and wall treatment, not merely the presence of walls |
| numerical_claim | quoted error or comparison | an error, tolerance, delta or ranking is reported |
| transient_quantitative | transient quantitative result | a time-dependent field contributes to a reported number, even for post-only work |
| statistic | statistic reported | mean/RMS/PSD or any aggregate over several time sets |
| discretization_claim | discretization claim | wording such as grid/mesh/time-step independent, converged, insensitive, or uncertainty due to discretization |
| multi_run | cross-run comparison | runs share a figure, table, ranking or conclusion |
| figures | figures or tables delivered | a figure or table is part of the deliverables |

Record every premise in `run.json.premises` as `true`, `false` or `null` (undetermined). A `null` premise requires the gate to be declared and prevents a PASS by assumption. Ambiguous premise is a missing decision: use `references/modes.md#decision-policy`; never ask the user to choose arbitrary gates.

## Gate groups

| Group | Members |
| --- | --- |
| core | environment, inputs, baseline_audit, delivery |
| solver | initialization, convergence, conservation |

## Verdict state machine

| Verdict | Meaning | Allowed transition |
| --- | --- | --- |
| PASS | criterion met by current evidence **and** physically inspected; a mechanical schema check alone cannot award PASS — a named `approver` is required on the gate entry, and figure/table gates need a recorded visual inspection method | remains PASS until inputs, contract or state change |
| EVIDENCE-COMPLETE | every declared evidence artifact is present, finite and internally consistent, but no human/vision sign-off exists; this is the ceiling of a mechanical checker and is not a physical or figure verdict | may rise to PASS only after a named approver records the physical/figure inspection; never written on a gate whose premise is false |
| FAIL | criterion contradicted | fix and remeasure; accept as `FAIL-ACCEPTED`; or BLOCK |
| FAIL-ACCEPTED | named authority accepts the measured miss and consequence | never relabel PASS |
| UNKNOWN | premise true but evidence absent or invalid | produce valid evidence or BLOCK |
| N/A | premise false | becomes applicable only through a recorded scope or state change |
| BLOCKED | required evidence or action is unreachable | deliver reachable work and the exact blocker |

The machine checker awards `EVIDENCE-COMPLETE`, not `PASS`. `PASS` needs the same evidence
contract plus a `approver` (a named person or named vision-model run) and an inspection method
that is not `receipt-only`; a gate promoted to PASS without them fails schema validation.
`figure_table_integrity` PASS additionally requires every figure and table to carry
`inspected: true` with a non-`receipt-only` method. A PASS record without a named approver
is an overclaim, not a shortcut.

A mutation that can affect a gate invalidates its prior verdict. Re-run that gate and every dependent gate; never carry PASS forward by assumption.

## Compatibility-closure interpretation

- This gate proves only the exercised route and operations. It does not convert an officially unsupported patch level into a supported one.
- Record the four compatibility fields separately: `verdict` (overall), `official_support` (vendor statement for the installed combination), `runtime_compatibility` (what was actually exercised) and `runtime_line` (the route or profile line). On a profile route, store `profile.id` and the profile fingerprint (`profile.fingerprint`, the pinned profile's `fingerprint.profile` value) beside them.
- `mutations_allowed` is a runtime permission, not an official-support claim. A true value with `official_support` unsupported remains an experimental route.
- A smoke iteration count is a work bound, not a convergence criterion. Keep Convergence and Conservation `UNKNOWN` unless their separately frozen criteria pass.
- Static validation misses or false positives remain visible. A mutation may proceed only when the live path, activity, current value and rollback/readback are independently proven and project policy explicitly permits the degraded route.
- Saved-output acceptance requires both case and data, a successful reload in a fresh or reset owned session, and a repeated finite result using the same definition.

## Dependency order

Gate ids in blocking order; `{...}` are peers:

`environment → compatibility_closure → inputs → baseline_audit → resource_capacity → mesh → initialization → {convergence, conservation} → {wall_resolution, reference_consistency} → {time_step_independence, statistical_stationarity, grid_independence} → cross_run_comparability → figure_table_integrity → delivery`

Only a dependent `PASS` is blocked by an upstream `FAIL`, `UNKNOWN`, `BLOCKED` or missing verdict. Independent audit work still proceeds, and downstream gates may truthfully record `FAIL`, `FAIL-ACCEPTED`, `UNKNOWN` or `BLOCKED`; an accepted miss is never relabelled PASS. Gates joined in one `{...}` stage are peers and never block each other. `compatibility_closure` is a qualification route that stands beside `environment`, not a replacement for Mesh, Initialization, Convergence or Conservation. Convergence and Conservation are peer solver-quality gates: final quantitative claims normally require both, but neither gate contains the other.

## Thresholds

Thresholds are task- and physics-specific. Record the value, comparison operator, denominator or window, sign convention and source before execution; a number without that definition is not a criterion.

A comparison with a paper, scheme or other external mesh is a Reference consistency claim against a predeclared metric. A zone named by that comparison but absent from the geometry makes that comparison N/A. It does not satisfy Mesh. Whether a measured y+ or quality value is physically appropriate is never judged by the evidence checker; the checker only requires the declared record to be complete and internally consistent.

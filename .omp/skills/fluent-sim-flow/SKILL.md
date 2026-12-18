---
name: fluent-sim-flow
description: Run or audit formal Fluent simulation lifecycles with evidence gates. Use for frame/baseline, mesh/setup, steady/transient solves, convergence and conservation, validation, offline rendering within a run, solver/license/resource recovery, parameter studies, and delivery.
---

# Fluent Simulation Flow

One invariant: **claim = value + definition + provenance + verdict + named approver**. Verdict semantics live in `references/gates.md#verdict-state-machine`; no evidence means `UNKNOWN`, and a machine-only result is never called verified.

## Non-negotiables

- Source geometry, mesh, case/data and projects are read-only; overwriting a source input is never an option. Writes go to a unique run directory; a changed input is a new file with its own lineage.
- Mode bounds side effects. Reading or post-processing does not authorize initialization, iteration, time advancement, remeshing, setup mutation, or overwrite. Use the read-only PrePost route in `references/pyfluent-api.md`; route standalone data work to `fluent-data-offline`.
- Inspect before mutating: discover the live object, probe it, validate the smallest change, execute, then read back the same path.
- A resumed field is not initialized. An attached user-owned session is not terminated without explicit ownership and exit permission; cleanup failure blocks.
- Thresholds are declared before results and cite their source. Stability changes are events with before/after values, never hidden tuning.
- One reference definition governs each comparison. Missing fields, failed loaders, NaN/Inf and unconverged results remain visible.
- Declare side effects from behavior, not annotations: a tool may lack annotations, or claim read-only while launching sessions or writing files.
- A monitor tail is not convergence, a field sample is not a reduction, a snapshot apply is a case replacement, and a resilient checkpoint is not a gate `PASS`.
- Declare the field route. Exact FieldData/SVAR, unit, session-context, event and journal semantics live in `references/pyfluent-api.md`; empty or missing data is never zero.
- Dependency resolution, import success and server startup are not session, result or physical evidence; record each level separately.

## Gate applicability

Declare the set and its premises in Frame; `references/gates.md` owns ids, criteria and evidence. The table is a projection of its premise-detection rules.

| Gate | Applies when |
|---|---|
| Environment, Inputs, Baseline audit, Delivery | always |
| Resource capacity | any launch/load/solve/extraction/render, large file, or a comparison that starts extra sessions |
| Compatibility closure | an unsupported or degraded solver-client route is being qualified |
| Mesh | a mesh is generated, modified, validated, or used as solve input |
| Initialization | a solver run is requested |
| Convergence | iterations or time steps run |
| Conservation | conserved transport occurs: open boundaries, sources, or accumulation in a closed domain |
| Wall resolution | a wall-bounded model depends on near-wall resolution |
| Reference consistency | errors or comparisons are quoted |
| Time-step independence | transient results are used quantitatively |
| Statistical stationarity | transient statistics are reported |
| Grid independence | discretization accuracy is claimed or required |
| Cross-run comparability | two or more runs are compared |
| Figure/table integrity | figures or tables are delivered |

A false premise yields `N/A` with a reason. A true premise without evidence yields `UNKNOWN`; an undetermined premise still requires the gate to be declared and cannot support `PASS`.

## Sequence

Fast vs full track: quick read-only checks or single-figure deliveries only need read-only source preservation, render/probe receipts, and non-`receipt-only` visual inspection. **Fast track is complete when** the receipts exist and the figure or sampled result has been opened and inspected; otherwise enter the full 5-phase sequence, the Fluent write handoff in `references/modes.md`, and `validate_run.py`. Figure details live in `references/visualization.md`; publication composition stays in `journal-figure`.

1. **Frame** — choose the mode from `references/modes.md`; state the decision, physics, outputs, allowed mutations, premises, resources, stopping limits, metrics, acceptance criteria and gates. Read `references/modes.md#decision-policy` only for decisions the files cannot answer; initialize the run directory via `python -m omp_platform.checks.init_run` or `omp_platform.guarded_run.GuardedFluentRun` (never hand-write a stripped `run.json` missing `premises` or `wall_resolution`).
   **Complete when:** the `frame_run` predicate in `references/steps.md#steps` is satisfied.
2. **Baseline** — establish environment compatibility, adapter/tool inventory and session ownership; probe `ansys.fluent.core.offline` versus `FileSession`, then load case before paired data when required; inventory mesh, zones, models, materials, BCs, units, operating/reference values, numerics, initialization state, monitors and fields. Record `field_route`, `domain_name`, `zone_names`, `units` and `settings_source`. No mutation yet.
   **Complete when:** the `baseline_session` predicate in `references/steps.md#steps` and the selected mode's precondition row are satisfied.
3. **Execute** — follow `references/execution.md` and route capabilities through `references/adapters.md`: choose the cheapest evidence route (metadata → bounded sample → reduction → zone array → flux/DPF), then preflight → checkpoint → smallest validated mutation → readback. Local PyFluent scripts MUST run inside `omp_platform.guarded_run.GuardedFluentRun` so `resource_status.json`, `derived/baseline.json`, `derived/mesh.json`, `derived/fluxes.json`, `derived/wall_resolution.json` (`wall-yplus`), and `derived/convergence_check.json` are enforced on exit. Batch field requests and release arrays; SVAR writes need separate authorization. Mesh checks precede solving; monitors and stopping conditions precede iterations; transient and specialized branches follow `references/branches.md`. Save checkpoints and the final case/data pair. `setup`, `mesh`, `resume`, `fresh-solve`, and a `study` whose children use one of those modes hand the Fluent write to `cfd-runner` (`references/modes.md`).
   **Complete when:** the `execute_solve` predicate in `references/steps.md#steps` is satisfied.
4. **Verify** — apply every declared gate with `references/gates.md`; run `python -m omp_platform.checks.validate_run <run_dir> --check-inputs` (exit code `0` is mandatory before claiming closure); test one real value before bulk extraction; audit units, location, phase/species, time/set and averaging; after an SVAR write, read back the same domain/zone; convert TUI units before `reference_consistency`; open figures instead of accepting file existence.
   **Complete when:** the Verify predicates in `references/steps.md#steps` are satisfied and every declared gate has one verdict with reproducible evidence.
5. **Decide** — a non-PASS verdict routes through `references/recovery.md` and returns to the failed phase; changed scope returns to Frame. An `EVIDENCE-COMPLETE` verdict is a valid handover ceiling for a mechanical run but is never labelled verified: promote it to PASS only after a named approver records the physical/figure inspection.  
   **Complete when:** the `decide_delivery` predicate in `references/steps.md#steps` is satisfied.

Legacy revision-3 runs remain read-only and keep their original exit code. Use the repo-root `scripts/migrate_run.py` to create a new revision-4 run: inputs are copied and re-hashed, evidence is re-laid out, and every grant, gate sign-off and figure inspection is reset for renewed review. Never migrate in place.

Use each project's run index, INDEX.md, to locate runs. Inspect artifacts through `list_artifacts`, `show_artifact` and `export_artifact`; these views are manifest-backed, bounded, and never permit path escape or in-run export destinations. Re-audit and run-owned re-render allocate the next Result Version automatically and reset `current.signoff_status` to `pending-signoff`.

## Reference loading

| File | Read when | Owns |
|---|---|---|
| `references/adapters.md` | before the first live call; for a comparison, offline reader or control plane | capability discovery and tool-family routing |
| `references/visualization.md` | a contour, vector, mesh or stack figure is requested, publication resolution is specified, or figures enter a docx/PDF | offline CFD rendering, geometry/legend QC and effective dpi; publication composition stays in `journal-figure` |
| `references/measurement-schemes.md` | pitot points, measurement diameters or ultrasonic chords are derived or reported | point/line geometry, azimuth, weights, sampling and label caveats |
| `references/portability.md` | first use in a project, or before sharing/copying the skill | portability contract, runtime discovery, degraded operation |
| `references/modes.md` | Frame; any scope change | mode router, preconditions, authorization, transitions, decision policy |
| `references/steps.md` | Frame when freezing steps; Verify when auditing step coverage; when changing the workflow contract | canonical workflow steps, required evidence/gates, tool-phase projections, recovery routes and owners |
| `references/branches.md` | active physics is transient or specialized, or a study, offline reader or control plane is used | branch deltas, assertions and gates |
| `references/gates.md` | Frame and Verify | canonical gate ids, premises, criteria, evidence, verdicts |
| `references/validator-map.md` | a verdict surprises you, or you are changing a gate, a vocabulary value or an evidence field | validator file map, hard invariants, and where each rule is enforced |
| `references/execution.md` | before the first Fluent call | tool-neutral execution protocol |
| `references/templates.md` | only when hand-writing or repairing an evidence file, or changing its schema; normal runs use `init_run.py` / `RunArtifactStore` | run/event/gate/output schemas |
| `references/recovery.md` | a call, gate or solver fails | classification and safe recovery ladder |
| `references/license-recovery.md` | license checkout fails or recovery is requested | optional license-recovery handoff and re-entry |
| `references/resource-recovery.md` | low memory/commit/disk, memory failure, unexpected exit, or resource planning | diagnosis, containment, continuation |
| `references/pyfluent-api.md` | before any session, settings, field/SVAR, event, offline reader, journal, resilient or legacy call | exact client API names, capability probes and boundary conditions |
| `references/official-basis.md` | auditing thresholds or provenance | official versus project rules |

See [tested offline calls](examples/workflow-examples.md) when the client needs concrete request examples.

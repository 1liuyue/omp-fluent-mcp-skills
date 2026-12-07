---
name: fluent-sim-flow
description: Run or audit Fluent simulations with evidence gates. Use for case/data inspection, setup/meshing, steady/transient solves, convergence and conservation review, parameter studies, offline readers, resilient/license/resource recovery, and reproducible handover.
---

# Fluent Simulation Flow

One invariant: **claim = value + definition + provenance + verdict + named approver**. A mechanical check can award at most `EVIDENCE-COMPLETE` (evidence present, finite, internally consistent); `PASS` additionally needs a named approver and a non-`receipt-only` inspection. A file under the run directory decides every verdict; no evidence means `UNKNOWN`, not PASS, and a machine-only result is never called verified.

## Non-negotiables

- Source geometry, mesh, case/data and projects are read-only; overwriting a source input is never an option. Writes go to a unique run directory; a changed input is a new file with its own lineage.
- Mode bounds side effects. Reading or post-processing does not authorize initialization, iteration, time advancement, remeshing, setup mutation, or overwrite; prefer `PrePost` mode (`FluentMode.PRE_POST`) for live read-only inspection and `fluent-data-offline` for pure data/offline workflows.
- Inspect before mutating: discover the live object, probe it, validate the smallest change, execute, then read back the same path.
- A resumed field is not initialized. An attached user-owned session is not terminated without explicit ownership and exit permission; cleanup failure blocks.
- Thresholds are declared before results and cite their source. Stability changes are events with before/after values, never hidden tuning.
- One reference definition governs each comparison. Missing fields, failed loaders, NaN/Inf and unconverged results remain visible.
- Declare side effects from behavior, not annotations: a tool may lack annotations, or claim read-only while launching sessions or writing files.
- A monitor tail is not convergence, a field sample is not a reduction, a snapshot apply is a case replacement, and a resilient checkpoint is not a gate `PASS`.
- Session context and ownership are explicit: use `using(session)` or `settings_source`; launch-time properties (resilient, container/PIM, cleanup) cannot be retrofitted to an attached session.
- Declare the field route: `field_data` for surface samples; `solution_variable_data` for zone arrays or writes with separate authorization; `reduction`/`ExpressionBuilder` for weighted metrics. Empty or missing data is never zero.
- Settings accept `ansys.units.Quantity` / `(value, unit)` or SI; TUI and Scheme use current Fluent units. Record conversions and the `VariableCatalog` descriptor before comparing values.
- Event callbacks are lightweight and may run on a worker thread; streamed monitor rows may duplicate and must be deduplicated by iteration. Neither a callback nor a tail is a convergence verdict.
- `rp_vars`, Scheme and TUI bypass the Python journal and static validation; use them only as a recorded compatibility route.
- Dependency resolution, import success and server startup are not session, result or physical evidence; record each level separately.

## Gate applicability

Declare the set and its premises in Frame; `references/gates.md` owns ids, criteria and evidence.

| Gate | Applies when |
|---|---|
| Environment, Inputs, Baseline audit, Delivery | always |
| Resource capacity | any launch/load/solve/extraction/render, or a comparison that starts extra sessions |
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

Fast vs full track: quick read-only checks or single-figure deliveries only need read-only source preservation, render/probe receipts, and non-`receipt-only` visual inspection; formal solves, setup/mesh mutations, and external deliveries take the full 5-phase sequence, the Fluent write handoff in `references/modes.md`, and `validate_run.py`.

1. **Frame** — choose the mode from `references/modes.md`; state the decision, physics, outputs, allowed mutations, premises, resources, stopping limits, metrics, acceptance criteria and gates. Read `references/questions.md` only for decisions the files cannot answer; initialize the run directory via `.omp/skills/fluent-sim-flow/scripts/init_run.py` or `omp_platform.guarded_run.GuardedFluentRun` (never hand-write a stripped `run.json` missing `premises` or `wall_resolution`).  
   **Complete when:** `run.json` freezes objective, authorization, premises, metrics, criteria, inputs and declared gates.
2. **Baseline** — establish environment compatibility, adapter/tool inventory and session ownership; probe `ansys.fluent.core.offline` versus `FileSession`, then load case before paired data when required; inventory mesh, zones, models, materials, BCs, units, operating/reference values, numerics, initialization state, monitors and fields. Record `field_route`, `domain_name`, `zone_names`, `units` and `settings_source`. No mutation yet.
   **Complete when:** the selected mode and every `Mode preconditions` row in `references/modes.md` are proven from file or live state.
3. **Execute** — follow `references/execution.md` and route capabilities through `references/adapters.md`: choose the cheapest evidence route (metadata → bounded sample → reduction → zone array → flux/DPF), then preflight → checkpoint → smallest validated mutation → readback. Local PyFluent scripts MUST run inside `omp_platform.guarded_run.GuardedFluentRun` so `resource_status.json`, `derived/baseline.json`, `derived/mesh.json`, `derived/fluxes.json`, `derived/wall_resolution.json` (`wall-yplus`), and `derived/convergence_check.json` are enforced on exit. Batch field requests and release arrays; SVAR writes need separate authorization. Mesh checks precede solving; monitors and stopping conditions precede iterations; transient runs declare Δt, inner iterations, duration and sampling window. Save checkpoints and the final case/data pair. `setup`, `mesh`, `resume`, `fresh-solve`, and a `study` whose children use one of those modes hand the Fluent write to `cfd-runner` (`references/modes.md`).
   **Complete when:** the operation ran inside authorization and its state, transcript and outputs are preserved. A verified, delivered, or Delivery-`PASS` write-mode run also has a non-empty reviews/decision_audit_trail.md that names `cfd-runner`.
4. **Verify** — apply every declared gate with `references/gates.md`; run `.omp/skills/fluent-sim-flow/scripts/validate_run.py <run_dir> --check-inputs` (exit code `0` is mandatory before claiming closure); test one real value before bulk extraction; audit units, location, phase/species, time/set and averaging; after an SVAR write, read back the same domain/zone; convert TUI units before `reference_consistency`; open figures instead of accepting file existence.
   **Complete when:** every declared gate carries exactly one verdict from the `references/gates.md` state machine, with reason and reproducible evidence.
5. **Decide** — a non-PASS verdict routes through `references/recovery.md` and returns to the failed phase; changed scope returns to Frame. An `EVIDENCE-COMPLETE` verdict is a valid handover ceiling for a mechanical run but is never labelled verified: promote it to PASS only after a named approver records the physical/figure inspection.  
   **Complete when:** the handover states the conclusion level (`verified` only if every declared gate is PASS with a named approver or N/A and Delivery is PASS; otherwise `documented` or `unverified`), files, deviations, unresolved risks, session disposition and the exact rerun entrypoint.

## Reference loading

| File | Read when | Owns |
|---|---|---|
| `references/adapters.md` | before the first live call, or when a comparison, offline reader, control plane, field/monitor, snapshot/journal/resilient or renderer is used | capability discovery and tool-family routing |
| `references/visualization.md` | a contour, vector, mesh or stack figure is requested, publication resolution is specified, or figures enter a docx/PDF | offline rendering, geometry and legend QC, effective dpi and final-artifact checks |
| `references/measurement-schemes.md` | pitot points, measurement diameters or ultrasonic chords are derived or reported | point/line geometry, azimuth, weights, sampling and label caveats |
| `references/portability.md` | first use in a project, or before sharing/copying the skill | portability contract, runtime discovery, degraded operation |
| `references/modes.md` | Frame; any scope change | mode router, preconditions, authorization, transitions |
| `references/questions.md` | a material decision is absent, or more than one boundary zone is neither inlet nor outlet | infer/default/ask policy |
| `references/branches.md` | active physics is transient or specialized, or a study, offline reader or control plane is used | branch deltas, assertions and gates |
| `references/gates.md` | Frame and Verify | canonical gate ids, premises, criteria, evidence, verdicts |
| `references/validator-map.md` | a verdict surprises you, or you are changing a gate, a vocabulary value or an evidence field | validator file map, hard invariants, and where each rule is enforced |
| `references/execution.md` | before the first Fluent call, or before a field/monitor/snapshot/journal/resilient action | tool-neutral execution protocol |
| `references/templates.md` | Frame, or when writing any evidence file | run/event/gate/output schemas |
| `references/recovery.md` | a call, gate or solver fails | classification and safe recovery ladder |
| `references/license-recovery.md` | license checkout fails or recovery is requested | optional license-recovery handoff and re-entry |
| `references/resource-recovery.md` | low memory/commit/disk, memory failure, unexpected exit, or resource planning | diagnosis, containment, continuation |
| `references/pyfluent-api.md` | before any session, settings, field/SVAR, event, offline reader, journal, resilient or legacy call | exact client API names, capability probes and boundary conditions |
| `references/official-basis.md` | auditing thresholds or provenance | official versus project rules |

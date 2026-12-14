# Task modes and authorization

Choose one primary mode before opening Fluent. A task may move to a broader mode only when the user authorized the added side effects. Gate ids below are defined in `references/gates.md`; `scripts/gate_table.py` resolves the group names.

## Modes

| Mode | Minimum gates |
| --- | --- |
| `audit` | core |
| `post-only` | core |
| `setup` | core |
| `mesh` | core, mesh |
| `resume` | core, mesh, solver |
| `fresh-solve` | core, mesh, solver |
| `study` | core, cross_run_comparability |

The column is a floor, not the complete set. Conditional gates are added by premise, and every child run of a study declares and closes its own floor. Allowed mutations and solve permission are defined by `scripts/init_run.py` (`_MODE_MUTATIONS`, `_MODE_PREMISE_DEFAULTS`) and frozen into `run.json.authorization`.

## Mode preconditions

Baseline completes only when every precondition of the selected mode is proven from file or live state. These rows are the mode-specific completion criteria referenced by `SKILL.md`.

| Mode | Baseline precondition |
| --- | --- |
| `audit` | case or mesh metadata loads; zones, models, units and available fields are enumerated; unavailable data is recorded as unavailable, never as zero |
| `post-only` | saved case and, when fields or transient results are used, paired data load; at least one requested time/set, field and location resolves; one finite sample is read |
| `setup` | case loads; every target path is proven to exist, be active and be writable; an output copy lineage is writable; no solve state changes; `field_route`, `settings_source`, units and a snapshot/journal destination are recorded before the first mutation |
| `mesh` | geometry or mesh loads; units and named zones are enumerated; the topology check ran at least once; the new mesh destination is writable; `meshing_status` records the open workflow/task inventory; a beta workflow has beta features enabled; two-dimensional meshing is not switched; the `switch_to_solver`/`switch_to_meshing` capability is declared |
| `resume` | paired data loads; iteration or time level is greater than zero; residual or monitor history exists; target monitors resolve with an iteration dedupe key; initialization did not run in this run and will not run |
| `fresh-solve` | case or mesh loads; the Mesh gate is not fatally failed; the initialization method is explicit; monitors and a stopping rule exist; monitor names, dedupe key and interrupt policy are recorded; the output pair destination is writable |
| `study` | the common contract is frozen; at least two children are declared; each child has an isolated directory and record; comparison metric, time and location definitions are identical; the resource and license schedule is frozen; a local parametric study route is authorized as a solve child |

A precondition that cannot be proven leaves Baseline incomplete. It does not authorize a different mode.

## Authorization boundary

Reading a file, auditing settings, or post-processing saved fields does not authorize initialization, iteration, time advancement, remeshing, model changes, or overwriting an input. A broader action requires an explicit user request or an already-approved plan that names it. Applying a `CaseSnapshot` replaces the current case; starting a journal writes a file; a resilient checkpoint/rollback changes recovery state and may write files. Each is a side effect, not a read.

Overwriting a source input is never an option. A changed input is a new file with its own lineage, metadata and Inputs verdict.

Before any side effect, record:

- mode and objective;
- source inputs and output directory;
- session ownership (`owned` or `attached`) and cleanup permission;
- allowed mutations;
- resource and stopping limits;
- checkpoint cadence;
- snapshot/journal destination and whether resilient mode is requested.

For an attached user-owned session, preserve unsaved state before loading another case and disconnect without terminating it unless ownership and exit permission are explicit. Cleanup failure is a blocking state, not a retry prompt.

## Fluent write handoff

`audit`, `post-only`, and a single quick figure stay in this session.

`setup`, `mesh`, `resume`, `fresh-solve`, and a `study` whose children use any of those modes, hand every Fluent initialization, iteration, remesh, and setup change to `.omp/agents/cfd-*`. Only `cfd-runner` performs that write. This session keeps Frame, evidence files, and read-only probes.

A run of those modes whose `status` is `verified` or `delivered`, whose `conclusion_level` is `verified`, or whose Delivery verdict is `PASS`, has a non-empty .evidence/reviews/decision_audit_trail.md produced by `scripts/review_archive.py summarize`. The file names `cfd-runner`. `validate_run.py` rejects that closure without it. The trail's chain status is archive integrity, not a gate verdict.


## Mode transitions

| From | Trigger | Transition |
| --- | --- | --- |
| audit/post-only → setup/mesh/solve | missing evidence requires mutation | stop and obtain authorization |
| setup → fresh-solve | setup accepted and solve requested | create a new run record; keep setup evidence |
| resume → fresh-solve | existing field must be discarded | explicit approval; new output lineage |
| any → study | two or more runs become a comparison | freeze the common contract before launching children |
| live mode → license-recovery subflow | target license checkout fails | preserve mode and contract; delegate to `references/license-recovery.md`; require the probe; re-enter Preflight |
| live mode → resource-recovery subflow | memory, commit, disk pressure or a client memory failure | preserve mode and contract; delegate to `references/resource-recovery.md`; re-enter Preflight |
| any → blocked | license, incompatible version, missing pair, invalid mesh, cleanup failure, or absent required data | preserve evidence; no synthetic fallback |

A mode transition is recorded as an event, not silently edited into the original intent.

## Decision policy

Read files and live state first. Derive mode and gates from the objective; ask only for a material choice that evidence cannot answer.

### Three classes

| Class | Action | Examples |
| --- | --- | --- |
| Infer | inspect and record; do not ask | versions, zone inventory, existing models/BCs, available fields, saved iteration/time |
| Safe default | choose the conservative reversible option and state it | copy source, no GUI, minimum cores for inspection, no initialization, no overwrite |
| Must decide | ask before the irreversible, physical or costly branch | objective, changed physics/BCs, discard saved field, remesh criteria, solve budget, acceptance threshold, changing the input lineage, merging multiple wall zones |

No response to a must-decide question means preserve state and stop that branch. Continue independent read-only work.

### Wall-zone merge

Listing zones is inference. Choosing their topology is not. When more than one boundary zone is neither inlet nor outlet, ask whether to merge them into one wall zone before sizing, boundary conditions, remeshing, or a solve. Report the zone names and areas. A merge writes a new case and leaves the CAD faces unchanged. Either answer is required; do not merge, and do not keep the split as the intended wall, before the user answers. No answer means do not merge.

### Frame questions

Ask in one short batch, with a recommendation preselected.

| Missing decision | Offer |
| --- | --- |
| What decision must the result support? | setup audit · diagnostic · design check · comparison · prediction |
| What output is required? | gate report · numbers · figures/tables · reusable case/data · study comparison |
| What mutation is authorized? | read-only · setup copy · remesh · resume · fresh solve |
| What work limit applies? | cores, iterations/time steps, wall time, checkpoint cadence |
| What counts as acceptable? | metric, operator, threshold, denominator or window, sign convention and source |
| What is the comparison reference? | measured · design · solver boundary report · external publication |
| More than one boundary zone besides inlet and outlet | merge into one wall · keep the separate zones |

Do not ask “which gates?” Gates follow from mode, physics and claims.

### Physics changes

An existing case answers what is configured, not what ought to be configured. Ask before changing:

- steady/transient formulation, density/compressibility or gravity;
- energy, species, multiphase, radiation, combustion, porous or rotating models;
- material properties, sources and boundary values;
- turbulence/wall treatment and roughness;
- geometry scale, topology, local sizing or boundary layers.

State the current value, proposed value, physical consequence and which evidence becomes invalid.

### Acceptance definition

Convert prose into an executable criterion:

`metric + entity + time/location + averaging + units + operator + threshold + window/denominator + sign convention + source`

Example: “outlet mass-flow monitor coefficient of variation ≤0.1% over the last 50 iterations, after residuals meet their declared limits.” Avoid “looks stable” and bare percentages.

### Input lineage

Overwriting a source input is never an option. When a change to the input is required, the decision is whether to create a new copy and repoint the lineage; the original remains read-only and keeps its metadata.

### Question format

One decision per line. Include observed state, recommended choice, alternatives and consequence. Batch only materially different decisions; do not interrupt for facts tools can obtain.

### Parameter provenance

Tag geometry, local sizing, boundary-layer, and boundary parameters recorded in `derived/mesh.json` by provenance:

- `user_specified`: directly stated by the caller or frozen task specification.
- `inferred`: derived unambiguously from existing case topology, metadata, or a scaled multi-view CAD/drawing.
- `default`: conservative non-critical default chosen by policy and recorded with its concrete numeric value before generation.
- `calculated`: derived deterministically (bounding boxes, Reynolds number, first-layer `y+` estimate, area, cell/element counts) — compute instead of asking.
- `unresolved`: missing critical A-level parameter (dimension, physical unit/scale, fluid-vs-solid split, hidden 3D depth, or boundary-layer physics target).

Never silently promote an `unresolved` critical parameter to `default`, never infer physical scale directly from image pixel coordinates, and never reconstruct hidden 3D features from a single view without asking.

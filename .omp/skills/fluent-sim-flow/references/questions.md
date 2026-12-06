# Decision policy

Read files and live state first. Derive mode and gates from the objective; ask only for a material choice that evidence cannot answer.

## Three classes

| Class | Action | Examples |
| --- | --- | --- |
| Infer | inspect and record; do not ask | versions, zone inventory, existing models/BCs, available fields, saved iteration/time |
| Safe default | choose the conservative reversible option and state it | copy source, no GUI, minimum cores for inspection, no initialization, no overwrite |
| Must decide | ask before the irreversible, physical or costly branch | objective, changed physics/BCs, discard saved field, remesh criteria, solve budget, acceptance threshold, changing the input lineage, merging multiple wall zones |

No response to a must-decide question means preserve state and stop that branch. Continue independent read-only work.

## Wall-zone merge

Listing zones is inference. Choosing their topology is not. When more than one boundary zone is neither inlet nor outlet, ask whether to merge them into one wall zone before sizing, boundary conditions, remeshing, or a solve. Report the zone names and areas. A merge writes a new case and leaves the CAD faces unchanged. Either answer is required; do not merge, and do not keep the split as the intended wall, before the user answers. No answer means do not merge.

## Frame questions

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

## Physics changes

An existing case answers what is configured, not what ought to be configured. Ask before changing:

- steady/transient formulation, density/compressibility or gravity;
- energy, species, multiphase, radiation, combustion, porous or rotating models;
- material properties, sources and boundary values;
- turbulence/wall treatment and roughness;
- geometry scale, topology, local sizing or boundary layers.

State the current value, proposed value, physical consequence and which evidence becomes invalid.

## Acceptance definition

Convert prose into an executable criterion:

`metric + entity + time/location + averaging + units + operator + threshold + window/denominator + sign convention + source`

Example: “outlet mass-flow monitor coefficient of variation ≤0.1% over the last 50 iterations, after residuals meet their declared limits.” Avoid “looks stable” and bare percentages.

## Input lineage

Overwriting a source input is never an option. When a change to the input is required, the decision is whether to create a new copy and repoint the lineage; the original remains read-only and keeps its metadata.

## Question format

One decision per line. Include observed state, recommended choice, alternatives and consequence. Batch only materially different decisions; do not interrupt for facts tools can obtain.

## Parameter provenance

Tag geometry, local sizing, boundary-layer, and boundary parameters recorded in `derived/mesh.json` by provenance:

- `user_specified`: directly stated by the caller or frozen task specification.
- `inferred`: derived unambiguously from existing case topology, metadata, or a scaled multi-view CAD/drawing.
- `default`: conservative non-critical default chosen by policy and recorded with its concrete numeric value before generation.
- `calculated`: derived deterministically (bounding boxes, Reynolds number, first-layer `y+` estimate, area, cell/element counts) — compute instead of asking.
- `unresolved`: missing critical A-level parameter (dimension, physical unit/scale, fluid-vs-solid split, hidden 3D depth, or boundary-layer physics target).

Never silently promote an `unresolved` critical parameter to `default`, never infer physical scale directly from image pixel coordinates, and never reconstruct hidden 3D features from a single view without asking.

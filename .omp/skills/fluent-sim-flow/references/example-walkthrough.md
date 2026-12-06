# Branch walkthroughs

Examples exercise routing; they add no rules. Follow the authoritative reference rather than reproducing its steps.

## Resume a steady saved solution

Request: continue a saved case/data to convergence and produce figures.

1. **Frame:** mode `resume`; authorize iteration and new checkpoints, not initialization. Declare convergence, conservation, wall resolution when applicable, figure and core gates. Freeze residual/monitor rules and the work limit.
2. **Baseline:** prove the data is loaded and the time or iteration level is above zero; inventory real monitors. Missing target monitors are a pre-solve gap, so add them to a case copy and read them back.
3. **Execute:** checkpoint, run a bounded segment, inspect, continue inside budget, save a new pair.
4. **Verify:** residuals alone cannot pass Convergence; target stability and Conservation must also pass. Inspect actual images.
5. **Decide:** a persistent continuity stall stays FAIL/BLOCKED or FAIL-ACCEPTED with consequence; it never becomes PASS because other equations converged.

## Post-process transient saved results

Request: contours and section means only; no solve.

1. **Frame:** mode `post-only`; solver-run gates are N/A. Time-step independence and stationarity apply only if the requested quantitative claims invoke them.
2. **Baseline:** use `references/branches.md` for the offline reader branch; confirm case/data pair, available time sets, fields, phases, locations and units.
3. **Execute:** select an explicit set/window; test one value; export raw data; derive metrics; render.
4. **Verify:** if Conservation is applicable but the reader cannot supply a reduction, the verdict is UNKNOWN, not N/A. A missing field is UNKNOWN, never zero.
5. **Decide:** deliver verified figures/metrics and list every unavailable claim separately.

## Build a mesh series and compare runs

Request: demonstrate grid independence.

1. **Frame:** mode `study`; freeze geometry, physics, numerics, target metrics, mesh family, refinement ratios and tolerance. Declare Mesh, Cross-run comparability and Grid independence.
2. **Baseline:** audit geometry scale and named regions once; create a study manifest and isolated child runs.
3. **Execute:** generate and check one mesh at a time; solve each child by the same initialization/continuation policy; avoid parallel launches unless resources and licenses were authorized.
4. **Verify:** compare topology/quality and target metrics; disclose any non-monotonic behavior and use GCI only when its assumptions are met.
5. **Decide:** Grid independence passes only against the frozen metric and tolerance. “Three meshes exist” is evidence volume, not a verdict.

## Compare two cases

A comparison starts isolated sessions, so the Resource capacity premise is true. Declare the comparison, the product version and the one-at-a-time rule; record both launch costs and, for every owned session, the cleanup proof the tool returns — cleanup that is not proven is an error and a blocking state, not a gap to fill. The output is a setup or result diff, never a physics verdict.

## Change physics after seeing results

Return to **Frame**. State the observed mismatch, proposed physical change, basis and invalidated evidence. Create a new lineage; never treat the changed run as numerical recovery of the old contract.

## Recover from resource pressure or an unavailable license

Keep the current mode, physical contract and checkpoint lineage. Route the failure:

- resource pressure or a client memory failure → `references/resource-recovery.md`;
- target license checkout or license service failure → `references/license-recovery.md`.

Both references own the recovery sequence and its acceptance probe. Return to Preflight only when that reference's probe passes; then re-evaluate Environment, Resource capacity and every gate invalidated by restart, rollback or process-count change. A recovery probe authorizes no simulation work by itself.

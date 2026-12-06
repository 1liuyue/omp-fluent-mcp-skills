# Evidence contract

JSON examples show required semantics, not a mandatory implementation language. Paths are relative to the run directory unless marked absolute. The examples are independent snippets: a real run has one coherent set of files.

## Directory

```text
runs/<unique-run>/
  run.json                 frozen contract, lineage, current status
  events.jsonl             append-only mutations, retries, checkpoints
  gates.json               current verdicts, reasons and evidence links
  outputs.json             output manifest and inspection state
  resource_status.json     optional resource evidence, required when pressure occurs
  logs/                    solver/client transcripts
  checkpoints/             new case/data pairs
  raw/                     unmodified exports
  derived/                 metrics, series, flux tables and comparison tables
  derived/monitors.json    live monitor tails, dedupe key and finite statistics
  derived/fields.json      bounded samples, route/domain/zone/weight provenance and declared reductions
  derived/parametric_study.json  study/design-point inventory
  derived/journal.py       session Python journal, when recorded
  figures/                 images and figure manifest payloads
  reviews/                 required before write-mode closure: review_summary.json and decision_audit_trail.md
```

Write modes (`setup`, `mesh`, `resume`, `fresh-solve`, and a `study` with those children) require `reviews/` before `verified`, `delivered`, or Delivery `PASS`. Each isolated role writes paired JSON and Markdown handoff files under `reviews/` (chained by `upstream_handoff.sha256` without overwriting prior rounds). `scripts/review_archive.py summarize <run-dir>` writes `reviews/review_summary.json` and reviews/decision_audit_trail.md. The trail names `cfd-runner`. Multi-model review never awards gate `PASS`; `build_report.py` embeds the summary when present. `audit` and `post-only` may omit `reviews/`.

`derived/monitors.json` records `source` (`monitor-stream` or `callback`), `dedupe_key`, `callback_thread` and `last_iteration` in addition to the bounded tail and finite statistics. `derived/fields.json` records `route` (`field_data`, `solution_variable_data`, `reduction` or `offline`), `domain_name`, `zone_names`, `expression`, `weight`, `units`, `batch_id` and `dedupe_key`; a sample and a reduction are never merged into one record.

An external adapter may override the run-directory convention; it may not change file roles or evidence semantics.

## Enumerations

Every set below is parsed by `scripts/lint.py` and enforced by `scripts/validate_run.py`; keep the three in step.

- `schema_version` = `4`
- `mode` = `audit|post-only|setup|mesh|resume|fresh-solve|study`
- `verdict` = `PASS|EVIDENCE-COMPLETE|FAIL|FAIL-ACCEPTED|UNKNOWN|N/A|BLOCKED`
- `inventory_kind` = `mcp-tools-list|client-capabilities|offline-reader`
- gate names are the ids from `references/gates.md`
- `status` = `framed|baselined|executing|verified|delivered|blocked`
- `conclusion_level` = `verified|documented|unverified`
- `adapter_capability` = `live-solver|offline-reader|compare|control-plane|renderer|compatibility|post|other`
- `output_kind` = `data|table|report|checkpoint|log|other`
- `reference_kind` = `official|standard|project|task|unverified`
- `location` = `face|node|cell|mixed|volume`
- `operator` = `<=|<|>=|>|==|!=|abs<=|abs<|between|in`
- `inspection_method` = `operator-visual|operator-review|vision-model|receipt-only`
- `event_phase` = `frame|baseline|execute|verify|decide|recovery|cleanup`
- `event_status` = `success|failed|partial|unknown`
- `child_status` = `PASS|FAIL|UNKNOWN|BLOCKED`
- `resource_layer` = `host|solver|client|post|render|unknown`
- `process_role` = `solver|mesher|client|post|renderer|db|compare`
- `probe_result` = `PASS|FAIL|UNKNOWN`
- `resource_decision` = `continue|restart-from-checkpoint|block`
- `resource_abort_metric` = `memory|commit|disk`
- `denominator_mode` = `total-inflow|total-outflow|gross-flow|smallest-boundary|reference`
- `flux_accuracy` = `flux-report|surface-integral|dpf-reconstruction`

Every timestamp (`created_utc`, `inventory_utc`, `evaluated_utc`, event `utc`, `mtime_utc`, `inspection.utc`, `observed_utc`) is ISO-8601 with an explicit timezone offset, e.g. `2026-01-01T00:00:00Z`. `created_utc` precedes every `inventory_utc` and `evaluated_utc`; event `utc` never decreases as `seq` increases. `operator` `between` takes `threshold` `[min, max]`, `in` takes a non-empty list, every other operator takes a single finite number.

## `run.json`

```json
{
  "schema_version": 4,
  "run_id": "example-run",
  "created_utc": "2026-01-01T00:00:00Z",
  "contract_revision": 3,
  "mode": "resume",
  "objective": {"decision": "example decision", "deliverables": ["gate report"]},
  "authorization": {
    "mutations": ["append evidence files", "iterate within budget"],
    "session_ownership": "owned",
    "exit_permission": false
  },
  "physics": {"time": "steady", "models": ["example-model"], "phases": []},
  "limits": {
    "cores": 1,
    "max_iterations": 100,
    "max_time_steps": 0,
    "checkpoint_every": 50,
    "abort": [
      {
        "metric": "commit",
        "threshold": 1073741824,
        "units": "bytes remaining",
        "action": "checkpoint and block before the next expensive operation"
      }
    ]
  },
  "premises": {
    "resource": true,
    "compatibility": false,
    "mesh": true,
    "solver_run": true,
    "iteration_or_time_step": true,
    "conserved_transport": true,
    "near_wall_dependence": false,
    "numerical_claim": true,
    "transient_quantitative": false,
    "statistic": false,
    "discretization_claim": false,
    "multi_run": false,
    "figures": true
  },
  "environment": {
    "solver": {"product_version": null, "service_pack": null, "build_id": null},
    "client": {"name": null, "version": null},
    "compatibility": {
      "verdict": null,
      "official_support": null,
      "runtime_compatibility": null,
      "runtime_line": null,
      "mutations_allowed": null
    },
    "profile": {"id": null, "fingerprint": null},
    "host": {
      "os": null,
      "cpu_count": null,
      "ram_total_bytes": null,
      "commit_limit_bytes": null,
      "free_disk_bytes": null
    },
    "schema_version": null,
    "schema_service_pack": null,
    "schema_service_pack_source": null,
    "schema_service_pack_evidence": null,
    "session_evidence": null,
    "license_evidence": null
  },
  "adapters": [
    {
      "id": "live-solver",
      "capability": "live-solver",
      "route": "<discovered server or client route>",
      "server_id": null,
      "server_version": null,
      "inventory_kind": "mcp-tools-list",
      "inventory_utc": "2026-01-01T00:00:00Z",
      "inventory_names": ["<tool-name>"],
      "inventory_sha256": null,
      "probe_evidence": "raw/probe-live-solver.json",
      "notes": null
    }
  ],
  "references": [
    {
      "id": "ref-design",
      "value": 1.0,
      "units": "kg/s",
      "location": "outlet face",
      "source": "task acceptance criterion",
      "kind": "task"
    }
  ],
  "metrics": [
    {
      "id": "outlet-flow",
      "field": "mass-flow",
      "entity": "outlet",
      "location": "face",
      "time": "final",
      "averaging": "area-weighted",
      "units": "kg/s",
      "reference_id": "ref-design"
    }
  ],
  "criteria": [
    {
      "id": "flow-tolerance",
      "metric_id": "outlet-flow",
      "operator": "<=",
      "threshold": 0.01,
      "window_or_denominator": "relative to reference",
      "source": "task acceptance criterion"
    }
  ],
  "inputs": [
    {
      "role": "case",
      "path": "<absolute source path>",
      "size": 1024,
      "mtime_utc": "2026-01-01T00:00:00Z",
      "sha256": null
    }
  ],
  "child_runs": [],
  "comparisons": [],
  "gates_declared": [
    "environment",
    "inputs",
    "baseline_audit",
    "resource_capacity",
    "mesh",
    "initialization",
    "convergence",
    "conservation",
    "reference_consistency",
    "figure_table_integrity",
    "delivery"
  ],
  "status": "baselined",
  "conclusion_level": "unverified"
}
```

`premises` must contain every premise id from `references/gates.md`. Use `false` only when the premise is disproven; use `null` when undetermined. `environment` and `adapters` are required even when a field is unknown. Every `adapters[]` entry records the capability, the discovered route and an inventory: `inventory_kind` (`mcp-tools-list` for an MCP server, `client-capabilities` for a direct client, `offline-reader` for a file reader), `inventory_utc`, a non-empty `inventory_names`, an optional `inventory_sha256`, and a required `probe_evidence` — a run-relative file that exists and is non-empty and holds the probe receipt for that route. An MCP route's names come from the live `tools/list`; a direct client or offline reader records what an actual probe exposed. An import name is not an inventory and never stands alone. Never copy a tool count or signature from documentation.

`environment.schema_version` and `environment.schema_service_pack` carry the solver settings schema and service pack; `null` means UNKNOWN and is never zero or inferred from a directory name. `schema_service_pack_source` records where the value came from and `schema_service_pack_evidence` records the corresponding receipt or compatibility-report evidence; both are required keys and may stay `null` only while the service pack is UNKNOWN. Once `schema_service_pack` is known, both provenance fields are non-empty. `environment.profile.fingerprint` is the pinned profile's `fingerprint.profile` value (64 hex or null), recorded with `profile.id` whenever a pinned profile route is used and left null otherwise. `environment.session_evidence` and `environment.license_evidence` are run-relative files proving a session record and a license probe. Environment PASS requires both when either a live adapter route (`mcp-tools-list` or `client-capabilities`) exists or the mode necessarily runs a solver (`resume`, `fresh-solve`, or a `study` with such a child). Only an all-offline, non-solving route leaves them `null`; it never invents evidence.

`gates.json` gate entries carry `approver` and `approval_method` for `PASS` only. `approver`
is a named person or a named vision-model run; `approval_method` must be one of
`operator-visual|operator-review|vision-model` and may never be `receipt-only`. Every other
verdict leaves both fields `null`. A machine checker awards `EVIDENCE-COMPLETE` (evidence
present, finite, internally consistent) and never `PASS`: `PASS` is a human/vision sign-off
of the same evidence. Only `FAIL-ACCEPTED` uses `accepted_by` and `consequence`.
Use `contract_revision: 3` consistently in run, gates and outputs. Revision 3 requires the write-mode review trail at closure. An earlier revision of schema 4 returns `STALE` (exit 4); preserve the old verdicts and re-evaluate evidence rather than changing the revision alone.
Frame creates `run.json`, `events.jsonl` (at least one frame event), `gates.json` and `outputs.json`. Later phases append events and replace verdicts; they never rewrite the frozen objective or the event history.

A child run records its own mode, floor and gate report. A comparison names only the declared independent variables:

```json
{
  "child_runs": [
    {"run_id": "study-point-a", "mode": "fresh-solve", "status": "PASS", "contract": "study-v1", "evidence": "children/point-a/gates.json", "reason": null},
    {"run_id": "study-point-b", "mode": "fresh-solve", "status": "PASS", "contract": "study-v1", "evidence": "children/point-b/gates.json", "reason": null}
  ],
  "comparisons": [
    {"id": "mesh-series", "runs": ["study-point-a", "study-point-b"], "fixed": ["physics", "numerics"], "varied": ["mesh-cell-count"], "metric_ids": ["outlet-flow"], "evidence": ["derived/mesh-comparison.json"]}
  ]
}
```

## `events.jsonl`

One JSON object per line. `seq` is unique and strictly increasing; `retry_of` points to an earlier `seq`. `utc` is ISO-8601 with an explicit timezone offset and never decreases as `seq` increases.

```json
{"utc":"2026-01-01T00:00:00Z","seq":1,"phase":"execute","action":"set","target":"<settings path>","mutating":true,"before":"<old>","after":"<new>","units":"<units>","reason":"<reason>","validation":"passed","readback":"<value read from the same path>","checkpoint":null,"status":"success","retry_of":null}
```

A successful mutating event must carry `target`, `before`, `after`, `reason` and `readback`. A retry appends a new event; it never replaces the failed one.

## `gates.json`

```json
{
  "contract_revision": 3,
  "gates": [
    {
      "name": "convergence",
      "premise": "bounded iterations ran",
      "criterion_ids": ["flow-tolerance"],
      "verdict": "PASS",
      "reason": "declared residual and monitor rules met",
      "observed": {"value": 0.004, "units": "kg/s", "window": "last 50 iterations"},
      "evidence": ["derived/convergence_check.json", "derived/series.json"],
      "evaluated_utc": "2026-01-01T00:00:00Z",
      "approver": "operator:liuyue",
      "approval_method": "operator-review",
      "accepted_by": null,
      "consequence": null
    },
    {
      "name": "wall_resolution",
      "premise": "no active model depends on near-wall resolution",
      "criterion_ids": [],
      "verdict": "N/A",
      "reason": "no near-wall treatment is active",
      "observed": {"value": null, "units": "", "window": ""},
      "evidence": [],
      "evaluated_utc": "2026-01-01T00:00:00Z",
      "approver": null,
      "approval_method": null,
      "accepted_by": null,
      "consequence": null
    }
  ]
}
```

`reason` is required for `UNKNOWN`, `N/A` and `BLOCKED`, and for `FAIL-ACCEPTED` beside its acceptance. Acceptance names the authority, measured miss, consequence and follow-up; it never relabels the gate `PASS`. A convergence `EVIDENCE-COMPLETE` or `PASS` cites `derived/convergence_check.json` and needs `solve_outcome` `converged`; `derived/series.json` alone is not enough. Optional `run.json.quantitative_claims` entries of kind `drag`, `separation` or `heat_load` cannot support Delivery until `derived/grid_series.json` records at least two meshes, fixed physics and numerics, and a finite `targets[].change` for each claimed `metric_id`.

## `derived/` artifacts

`derived/baseline.json` records the inventory read during Baseline:

```json
{"dimensions": 2, "zones": {"fluid": ["<zone>"], "boundary": ["<zone>"]}, "models": ["<model>"], "materials": ["<material>"], "units": {"length": "<unit>"}, "numerics": {"scheme": "<value>"}, "initialization": "<state>", "monitors": ["<monitor>"], "fields": ["<field>"], "source_event_id": 1}
```

`derived/series.json` records a residual or monitor history:

```json
{"name": "<monitor>", "location": "<location>", "units": "<units>", "x": [0, 1], "y": [0.1, 0.01], "source_event_id": 1}
```

`derived/fluxes.json` records one signed balance with its definitions:

```json
{
  "metric_id": "outlet-flow",
  "quantity": "mass-flow",
  "units": "kg/s",
  "sign_convention": "positive = inflow",
  "flux_set": ["inlet", "outlet", "wall"],
  "surfaces": [
    {"name": "inlet", "value": 1.0, "location": "face", "source": "derived/flux-report.json"},
    {"name": "outlet", "value": -1.0, "location": "face", "source": "derived/flux-report.json"}
  ],
  "denominator": {"mode": "total-inflow", "definition": "sum of inflow fluxes", "value": 1.0},
  "reported_net": 0.0,
  "recomputed_net": 0.0,
  "net_difference": 0.0,
  "relative": 0.0,
  "relative_criterion_id": "flow-tolerance",
  "accuracy": "flux-report",
  "single_sided": false
}
```

A single-sided flux set cannot support a relative-conservation verdict. Conservation PASS requires `sign_convention` `positive = inflow` and `flux_set`, at least two finite `surfaces[].value` entries whose signs contain both inflow and outflow, and `single_sided` explicitly `false`. It also requires `accuracy` of `flux-report` or `dpf-reconstruction` (`surface-integral` cannot support PASS). For the machine-only `EVIDENCE-COMPLETE` verdict, `accuracy` `surface-integral` is accepted when `precision_disclosure` is a non-empty string naming the lower-precision fallback and every source is a saved `compute_surface_integral` receipt (`status` ok, `tool` `compute_surface_integral`, and a `values` row whose surface and value match). Each `surfaces[].source` must be a run-relative JSON receipt: a saved `compute_boundary_flux` response (`status` ok, `accuracy` `flux-report`, `command` `results/report/fluxes/mass_flow`, and a `values` row whose surface and value match) or a saved `dpf_probe_results` response (`quantity` `surface-flux`, `flux.operator` `result.mass_flow_rate`, `flux.surface` equal to the name, and `flux.total_kg_s` equal to the value). A handwritten label is not a receipt. The validator does not judge physical equivalence beyond that match. It requires a `denominator` stating `mode`, `definition` and a positive finite `value`. For `total-inflow`, `total-outflow`, `gross-flow` and `smallest-boundary`, that value must equal the number recomputed from the signed surfaces; `reference` is an external positive scale and is not recomputed. It also requires finite `reported_net` and `recomputed_net`; `recomputed_net == sum(surfaces[].value)`; `net_difference == reported_net - recomputed_net`; and `relative == abs(recomputed_net) / denominator.value` within numerical tolerance. `relative_criterion_id` must resolve to a criterion listed by the Conservation gate, use the same `metric_id`, and the recorded `relative` must satisfy that criterion. The validator checks this arithmetic and declared threshold, not whether the chosen tolerance is physically appropriate.

With the compat tools, pass `receipt_run_dir` for an existing authorized run and use the returned run-relative `receipt` as `surfaces[].source`. Without it, save the full response verbatim, not only its numerical `record`.

`derived/mesh.json` records the sizing and boundary-layer readback. `local_sizing` false requires `controls` to be empty. Each applied control names its faces and gives a finite size, units and growth. `absent_controls` lists controls whose zones are not in the geometry; each needs a name and a reason. `boundary_layer` is null when none was declared; otherwise it records a positive layer count, the first-layer basis and a non-negative stair-step count. `quality` names the metric, the measured minimum and the limit source. No numeric quality limit is universal. Optional backward-compatible provenance fields may also record `parameter_provenance` (mapping key parameters to `value`, `units`, and `source` in `user_specified|inferred|default|calculated|unresolved`), `surface_mesh_check` (pre-volume curved-surface edge-length, aspect-ratio, and skewness readback), and `quality.worst_location`, `quality.metric_source`, and `quality.distribution_figure` — external metrics (such as `minSICN` or `surface-geometry-check`) must keep their real `metric` and `metric_source` and may never be relabelled as solver Orthogonal Quality or Skewness.

```json
{
  "local_sizing": true,
  "controls": [
    {"name": "outlet-face", "zones": ["outlet"], "size": 0.05, "units": "m", "growth": 1.2}
  ],
  "absent_controls": [
    {"name": "tracer-port", "reason": "zone is not in the geometry"}
  ],
  "boundary_layer": {"layers": 3, "first_layer_basis": "aspect-ratio", "stair_step_locations": 1},
  "quality": {"metric": "orthogonal-quality", "minimum": 0.3, "limit_source": "predeclared solver limit"}
}
```

`derived/wall_resolution.json` records one metric for every wall zone used in the coverage. Each zone has finite `min`, `area_weighted` and `max` in that order, a positive `area`, area units, and `covered`. A zone listed in `stair_step_zones` cannot be covered. `coverage.covered_area` is the sum of covered zone areas and `coverage.total_area` is the sum of every zone area. Pre-solve first-layer height or `cfd_calc.py yplus` sizing is only an input design target and never satisfies wall-resolution verification: `wall_resolution` PASS requires post-solve measured wall `y+` distribution readback from the solved case. The checker does not compare the metric with a universal y+ limit.

```json
{
  "treatment": "standard-wall-fn",
  "metric": "y-plus",
  "range_source": "run.json criterion wall-range",
  "zones": [
    {"name": "wall-01", "min": 12.0, "area_weighted": 40.0, "max": 80.0, "area": 10.0, "area_units": "m^2", "covered": true}
  ],
  "stair_step_zones": [],
  "coverage": {"covered_area": 10.0, "total_area": 10.0}
}
```

## `resource_status.json`

Required when resource pressure occurs or an expensive comparison is planned:

`run.json.limits.abort` is always present as a list. Each entry declares `metric` (`memory|commit|disk`), a positive finite `threshold`, non-empty `units`, and the `action` taken at that threshold. Resource capacity PASS requires at least one valid entry; an empty list is allowed only while that gate is not claimed PASS.

```json
{
  "observed_utc": "2026-01-01T00:00:00Z",
  "operation": "launch",
  "layer": "host",
  "host": {
    "ram_total_bytes": 0,
    "ram_available_bytes": 0,
    "commit_used_bytes": 0,
    "commit_limit_bytes": 0,
    "pagefile_bytes": 0,
    "free_disk_bytes": 0
  },
  "processes": [{"role": "solver", "owned": true, "pid": 0, "rss_bytes": 0}],
  "licenses": [{"feature": "<feature>", "in_use": 1, "checked_out_by": "owned-session"}],
  "solver": {"active": null, "solving": null, "cells": 0, "precision": null, "processes": 0},
  "failure": {"type": null, "message": null, "log": null},
  "checkpoint": {"case": null, "data": null, "verified": false},
  "containment": [],
  "changed_resources": [{"name": "processes", "before": 0, "after": 0}],
  "probe": {"action": "<probe>", "result": "UNKNOWN", "peak_rss_bytes": null},
  "decision": "continue"
}
```

Allowed `layer` values are `host|solver|client|post|render|unknown`; `processes[].role` is `solver|mesher|client|post|renderer|db|compare`; `probe.result` is `PASS|FAIL|UNKNOWN`; `decision` is `continue|restart-from-checkpoint|block`. Unknown observations remain `null`; a measured zero stays `0`.

## `outputs.json`

```json
{
  "contract_revision": 3,
  "outputs": [
    {
      "path": "derived/fluxes.json",
      "producer": "post-processing",
      "sources": ["input:case", "derived/baseline.json"],
      "kind": "table",
      "metric_ids": ["outlet-flow"],
      "units": "kg/s",
      "inspected": true,
      "inspection": {"method": "operator-review", "by": "<operator>", "utc": "2026-01-01T00:00:00Z"}
    }
  ],
  "figures": [
    {
      "kind": "contour",
      "path": "figures/contour.png",
      "renderer": "<solver-native or host-side aggregator>",
      "variable": "<field>",
      "selection": "<zone/surface/slice>",
      "time_or_set": "<time or data set>",
      "location": "face",
      "view": "<camera or orientation>",
      "range": {"min": 0.0, "max": 0.0},
      "clipping": "none",
      "units": "<units>",
      "source_data": "derived/<file>.json",
      "inspected": true,
      "inspection": {"method": "operator-visual", "by": "<operator>", "utc": "2026-01-01T00:00:00Z"},
      "receipt": {
        "bytes": 0,
        "width": 0,
        "height": 0,
        "non_blank_fraction": 0.0,
        "x_limits": [0.0, 1.0],
        "y_limits": [0.0, 1.0]
      },
      "render_receipt": "figures/render-receipt.json"
    }
  ]
}
```

`outputs[].inspected` and `figures[].inspected` are explicit booleans. A file existing on disk is not inspection. A renderer receipt proves only bytes, dimensions, ink fraction and axis limits; `inspection.method` is `operator-visual`, `operator-review` or `vision-model` for semantic checks, and `receipt-only` is reserved for `inspected: false`.

A figure is registered only in the `figures` block; `outputs[].kind` has no `figure` value and a `kind: "figure"` output is rejected. Every `outputs[].sources` entry and every `figures[].source_data` is either a run-relative file that exists and is non-empty, or an explicit `input:<role>` naming a declared `run.json.inputs` entry; an absolute source path is never run evidence. Figure/table integrity PASS needs at least one inspected figure or table, and a table output carries the same inspection record as a figure.

`figures[].kind` is optional and, when present, one of
`contour|vector|mesh|stack|xy|composite|animation`; figures published without it keep the common
checks only and are never retroactively required to declare new fields.
Figures may optionally record `requested_mode` (`auto|solver-native|host-offline`) and
`mode_fallback_reason` when routing differs from the requested mode, and reference-replication,
composite, or animation workflows may store `figures/plot_spec.json` alongside `render-receipt.json`
or `animation-receipt.json`.
`render_receipt` is an optional run-relative path to the field worker's
`render-receipt.json`; `receipt` remains an object and may be the full XY tool
response. A field receipt may carry `distribution` with finite sample count,
quantiles, near-endpoint and clipped fractions, association, sampling weight
and endpoint definition; a receipt without it is UNTESTED, never zero. Figure
QC (`figure_qc.py figures`) checks name/selection/location/time/units/range by
kind and consumes that record; endpoint clustering warns rather than fails.

An in-session `simulation_report` is not gate evidence unless it is registered in `outputs.json` with a producer and an inspection record.

## Final invariant

Exit success only when every declared gate is `PASS` or `N/A`, Delivery is `PASS`, and the validator ran with `--check-inputs` against unchanged inputs. Without that recheck a closed run reports `UNCLOSED`, never exit 0. `FAIL-ACCEPTED`, `UNKNOWN` and `BLOCKED` produce a usable handover, not a successful verification exit. Never replace an unknown value with zero, and never overwrite a source input to make a run reproducible.

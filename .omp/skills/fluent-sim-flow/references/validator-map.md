# Validator map: prose vs. the checker

`references/gates.md` is the contract; `scripts/evidence_checks/` is its implementation.
When the two disagree, the checker decides a run's verdict and the prose is the bug to fix.
Read this file instead of grepping the checker when a verdict surprises you.

## Which file owns what

| File | Owns | Read it when |
| --- | --- | --- |
| `references/gates.md` | gate ids, premise ids, criteria, verdict state machine | declaring gates, choosing a verdict |
| `scripts/gate_table.py` | parses `gates.md` tables into `Contract`; ids, premises, dependency order, enums (`STATUSES`, `ADAPTER_CAPABILITIES`, `INVENTORY_KINDS`, `RESOURCE_ABORT_METRICS`) | adding a gate or a vocabulary value |
| `scripts/validate_run.py` | CLI, exit codes, path/JSON loading, orchestration, `closure()` | wiring a run into CI, reading the receipt |
| `scripts/evidence_checks/run_schema.py` | `run.json` shape: premises, limits/abort, environment, adapters, criteria, inputs | a `schema.*` finding |
| `scripts/evidence_checks/gates.py` | `gates.json` verdict rules, evidence presence, approver rules, dependency + premise consistency, per-gate specifics | a `gate.*` finding |
| `scripts/evidence_checks/environment.py` | compatibility block, adapter inventory, profile pairing, environment PASS | `environment.*`, `profile.*` |
| `scripts/evidence_checks/conservation.py` | flux receipt/record arithmetic, `reported_net`/`recomputed_net`, relative imbalance | `conservation.*` |
| `scripts/evidence_checks/mesh_wall.py` | mesh record, boundary layer, y+ zones and coverage | `mesh.*`, `wall.*` |
| `scripts/evidence_checks/runtime_artifacts.py` | `resource_status.json`, event log, `closure()`, inputs recheck | `resource.*`, `events.*`, `input.*` |
| `scripts/evidence_checks/outputs.py` | `outputs.json` entries, figure/table inspection fields | `output.*`, `gate.figure` |
| `omp_platform/gate_schema.py` | compiles/verifies the generated schema | schema drift after editing `gates.md` |

## Hard invariants (all discovered from live failures)

1. **Cited evidence must exist.** Every string in `gates[].evidence`, `outputs[].sources`, and
   `adapters[].probe_evidence` is resolved under the run directory; a missing, empty, or
   escaping path is a structural finding for *any* verdict, including `UNKNOWN`.
   Implemented in `validate_run.py::_relative_file`.
2. **Verdict-specific fields are exclusive.** `PASS` needs a non-empty `approver` and a
   non-`receipt-only` `approval_method`; only `PASS` may set them. Only `FAIL-ACCEPTED` may set
   `accepted_by` and `consequence`. `FAIL` with a `consequence` is a structural error, not a
   warning — put the consequence in the `reason` text instead.
3. **Positive verdicts need evidence, and get extra checks.** `PASS`/`EVIDENCE-COMPLETE`/`FAIL`
   need a non-empty `evidence` list. Per-gate arithmetic (conservation, environment inventory,
   resource abort presence, delivery status) runs only for `PASS`/`EVIDENCE-COMPLETE`
   (`gates.py::_check_gate_specifics`), so a record can be shaped loosely while `UNKNOWN` and
   still fail the moment it is promoted.
4. **Upstream blocks positive verdicts.** A `PASS`/`EVIDENCE-COMPLETE` gate whose declared
   upstream is `FAIL`, `UNKNOWN`, `BLOCKED` or missing is rejected (`check_dependency_consistency`).
   Peers in one `{...}` stage never block each other. Downgrade to `UNKNOWN` with a reason rather
   than leaving a positive verdict under a blocked upstream.
5. **Premises bind verdicts.** Premise `false` requires `N/A`; `true` forbids `N/A`; undetermined
   (`null`) cannot support `PASS`/`EVIDENCE-COMPLETE`.
6. **Closure is stricter than a receipt.** `closed` requires every declared gate to be `PASS` or
   `N/A` *and* `delivery == PASS`. Exit codes: `0` PASS, `1` usage, `2` structural, `3` UNCLOSED,
   `4` stale contract. Exit `0` additionally requires `--check-inputs`.
7. **Environment evidence is structural.** `inventory_names` must be non-empty, an import name
   never counts, `inventory_utc` cannot predate `created_utc`, `profile.id` and
   `profile.fingerprint` are recorded together or not at all, and a `runtime_line` containing
   `profile` requires both.
8. **Records validated only on positive verdicts.** `derived/mesh.json` and
   `derived/wall_resolution.json` may hold `null` fields while their gate is `UNKNOWN`; the same
   fields must be complete and finite once the gate is `EVIDENCE-COMPLETE`.
9. **Numbers must be finite.** `reported_net`, `recomputed_net` and `net_difference` are finite
   numbers, `recomputed_net` equals the surface sum, and `relative` needs a declared denominator.
   A missing solver-reported net leaves the gate `UNKNOWN`; it is never backfilled.
10. **Figure inspection is recorded, not implied.** `figure_table_integrity` requires
    `inspected: true` with a non-`receipt-only` method for every figure and table once promoted;
    `scripts/figure_acceptance.py` additionally refuses a suite whose per-figure acceptance
    checklist (the `journal-figure` skill's §9 acceptance checklist) is missing or incomplete.

## Changing a rule

- A new gate: add the row to `gates.md` (id, premise, criterion, evidence) and a per-gate check
  in `gates.py` if the verdict needs arithmetic. `gate_table.py` parses the tables; run
  `python -m omp_platform.gate_schema` afterwards to keep the compiled schema in sync.
- A new vocabulary value (status, verdict, inventory kind, abort metric, adapter capability):
  change the set in `gate_table.py`; `gates.md` prose must name it in the same commit.
- A new `outputs.json` field: `outputs.py`. A new `resource_status.json` field:
  `runtime_artifacts.py`.

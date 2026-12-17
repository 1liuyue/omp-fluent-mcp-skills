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
| `omp_platform/evidence_io.py` | `RunArtifactStore`, run-relative path containment, fsynced atomic writes, strict finite JSON | artifact write failures, path escapes, partial evidence |
| `references/steps.md` | canonical workflow-step contract: lifecycle/tool phases, evidence levels, required gates, approval, recovery and owner | step cross-reference and coverage validation |
| `scripts/gate_table.py` | parse gates, modes and workflow steps into one versioned `Contract` | `contract.stale` / `contract.future`, step/gate/phase cross-references |
| `omp_platform/preflight_bundle.py` | aggregate L0-L2 checks, strict `derived/preflight_bundle.json`, abort-limit backfill | `preflight.*`, fail-fast setup/mesh/solve entry |
| `omp_platform/gate_evaluator.py` | runtime gate planning, dependency propagation, blocker attribution, named `FAIL-ACCEPTED` preservation | runtime `gates.json` before validator orchestration |
| `scripts/evidence_checks/convergence.py` | portable residual parsing, dedupe, cursor filtering, residual/monitor adjudication | convergence kernel shared by live and saved adapters |
| `omp_platform/convergence_verdict.py` | live/saved adapters and `convergence_check.json` / `series.json` assembly | `convergence.*`, live/offline parity |
| `omp_platform/monitor_audit.py` | `.out` dedupe, `min_iteration` cursor filtering, shared drift/p2p/slope verdicts | `convergence.monitor-unstable`, short post-mutation windows |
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
    `python -m omp_platform.render.figure_acceptance` additionally refuses a suite whose per-figure acceptance
    checklist (the `journal-figure` skill's §9 acceptance checklist) is missing or incomplete.
11. **Preflight blockers are real gates.** A present `derived/preflight_bundle.json` with
    blockers prevents Inputs, Baseline audit, Mesh, Resource capacity and Delivery from becoming
    positive unless that gate is a valid `FAIL-ACCEPTED`; each blocker is attributed by its `gate`
    field, and Delivery answers for every blocker. Garbled mesh names and STEP topology mismatch
    additionally produce `mesh.preflight-failed`. Historical runs without the bundle remain valid.
12. **Convergence uses only post-mutation evidence.** Non-iterate setting events record
    `at_iter`; residual and `.out` rows are deduplicated, then filtered to `iter > at_iter`.
    `evidence_checks/convergence.py` is the portable kernel; `convergence_verdict.py` supplies
    live and saved adapters with identical output structures. Legal outcomes are only
    `converged`, `unconverged`, `stalled`, `diverged`; monitor `FAIL` or an audit error blocks
    Convergence promotion with `convergence.monitor-unstable`.
13. **L4a rollback cannot be signed away implicitly.** Field-validation FAIL and dominant
    Class-C sensitivity write `rollback_target: "L0"`; the owning gate needs a named
    `FAIL-ACCEPTED` decision before Delivery can be positive.
14. **Risk tiers never relax the mode floor.** `fast` forbids `verified` and Delivery `PASS`;
    `engineering` and `delivery` require non-empty `input_provenance`. Omitted `risk_tier`
    preserves historical behavior.
15. **Rendering proves source metadata preservation.** `render_case_figure` compares source
    case/data size and nanosecond mtime before and after its child process; a mismatch returns
    `source_flowfield_mutated`, never a success receipt.
16. **Fluent writes require an active Permission Grant.** `run.json.authorization.grant` must name
    a human grantor, a valid scope, the current task hash and contract revision; revoked or stale
    grants cannot authorize `fluent-write` or `mesh-write`.
17. **PASS and FAIL-ACCEPTED are version-bound.** Both require `signoff.subject` matching the
    current contract revision, workflow-step hash, input digests, evidence digests, criteria and
    observed values. `Delegated PASS` additionally requires an active `full-delegation` grant whose
    `grant_id` and grantor match the signoff.
18. **Fluent writes cross the frozen workflow-step seam.** `run.json.steps` and `steps_sha256`
    must match the current contract; `execute_solve` additionally requires complete baseline, mesh
    and preflight evidence before `iterate()` can run.
19. **L4a evidence is projected, not hand-edited.** `GuardedFluentRun` scans `derived/l4a_*.json`
    into the runtime gate plan and registers those artifacts in `outputs.json`; a sensitivity
    `rollback_target: "L0"` blocks Delivery until rollback or named acceptance.
20. **Figure submission is a conjunction.** `compose_publication_figure` reports `submission_ready`
    only when figure QC, acceptance, journal audit and vision critic are all clean; missing QC
    inputs are `SKIPPED`, never a pass.
21. **Historical migration is copy-only and sign-off-resetting.** The repo-root `scripts/migrate_run.py` never
    writes the source run; it creates a new revision-4 run, re-hashes copied inputs, clears grants
    and sign-offs, marks figures uninspected, and records the source hash plus validation result
    in `.evidence/v1/receipts/migration.json`.
22. **Tool phases are projected from Workflow Steps.** `tool_registry.projected_phases` maps each
    owned tool to `references/steps.md`; the catalog stores the mapping, never a second phase policy.
23. **Authorized events carry grant identity.** `GuardedFluentRun` records the active `grant_id`
    on events emitted after a successful Permission Grant check.
24. **Current Result Version carries signoff state.** `current.json` and `manifest.current` use
    `pending-signoff` after promotion/version allocation and `signed` only after Delivery sign-off.
25. **Artifact views are manifest-backed and bounded.** `show_artifact` never returns binary
    content, and `export_artifact` refuses in-run destinations and accidental overwrite.
26. **Gate self-reference is canonicalized.** When gate evidence cites `gates.json`, signoff hashes
    use a stable projection of the current entry so writing its own sign-off cannot invalidate it.

## Changing a rule

- A new gate: add the row to `gates.md` (id, premise, criterion, evidence) and a per-gate check
  in `gates.py` if the verdict needs arithmetic. `gate_table.py` parses the tables; run
  `python -m omp_platform.gate_schema` afterwards to keep the compiled schema in sync.
- A new vocabulary value (status, verdict, inventory kind, abort metric, adapter capability):
  change the set in `gate_table.py`; `gates.md` prose must name it in the same commit.
- A new `outputs.json` field: `outputs.py`. A new `resource_status.json` field:
  `runtime_artifacts.py`.

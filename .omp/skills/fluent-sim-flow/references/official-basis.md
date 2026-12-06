# Provenance and threshold policy

Runtime state, the installed product's matching official documentation and current tool schemas outrank copied examples and historical notes.

## Source hierarchy

1. live solver state and current API/tool schema;
2. official documentation matching product version and patch;
3. generated client API for that version;
4. cited engineering standards and task acceptance criteria;
5. official tutorials as workflow examples;
6. project history as context only.

For this workspace, the PyFluent stable documentation (`https://fluent.docs.pyansys.com/version/stable/`) is the official source for session launch/context, settings/setup/models, fields and solution variables, events/monitors, run control, offline readers, journal and TUI conversion, resilient mode, usability/search, legacy interfaces, logging and meshing workflows. The guide's `file_reader` example path may be absent, but `ansys.fluent.core.offline.CaseFile`/`DataFile`/`ExpressionBuilder` and `FileSession` are separate capabilities: probe the actual imports and record the route instead of excluding the family. Semantic search needs the optional `nltk` extra; monitor names appear after initialization, while data-bearing monitor rows require at least one iteration.

Official PyFluent API and adapter extensions are separate. `wait_for_standbys` returns a readiness boolean; `auto-resync`/`ready_for_failover` are wrapper-level behavior, not official API and not failover proof. `auto_checkpoint` is recovery configuration, not a gate `PASS`.

Label each criterion `official`, `standard`, `project`, `task` or `unverified`. Store the source title, version, link or help path and interpretation beside the criterion.

## Compatibility interpretation

A compatibility record has four independent fields:

- `verdict`: the overall classification produced by the route;
- `official_support`: the vendor statement for the installed combination;
- `runtime_compatibility`: what this project actually exercised;
- `runtime_line`: the route or profile line that was exercised.

Store the profile identity and fingerprint beside them: `profile.id` and `profile.fingerprint`, the pinned profile's `fingerprint.profile` value, recorded on a profile route and left null otherwise. `mutations_allowed` is a runtime permission, not an official-support claim. A verified mutation on an officially unsupported combination is an experimental route; never present it as supported, and never let one field imply another.

An unresolved schema or service pack remains `UNKNOWN`; record it as `environment.schema_version` and `environment.schema_service_pack`, where `null` means UNKNOWN. Record `schema_service_pack_source` and `schema_service_pack_evidence` with every known service-pack value. It must not become zero or be inferred from a directory name. In a multi-install environment, bind the report and session to one installation; a profile manifest is authoritative for its root, and an explicit mismatch or multiple unbound roots is an error rather than a newest-install heuristic.

A compatibility report is a statement about versions and configuration. It does not prove the route: handshake, load, mutation, solve, reload and cleanup are separate evidence.

## Stable workflow basis

| Rule | Typical class | Reason |
| --- | --- | --- |
| check mesh after read, generation or topology change | official | invalid topology invalidates solving |
| create required interfaces before dependent checks | official | topology must represent the solved domain |
| initialize explicitly for a fresh solve; preserve a resumed field | official + project | solver semantics and evidence protection |
| evaluate residuals with target monitors and conservation | official | residual level alone does not prove engineering convergence |
| save case and data as a matching pair | official | setup and field state form one checkpoint |
| prefer Flux Reports for conserved flow rates; disclose Surface Integral fallback | official | the Fluent User's Guide says Surface Integral flow rates are less accurate than Flux Reports ([Surface Integration](https://ansyshelp.ansys.com/public/Views/Secured/corp/en/flu_ug/flu_ug_SurfaceIntegration.html)) |
| separate official support from runtime qualification | project | a working experiment is not a supported combination |
| treat a read-only annotation as a hint | project | server annotations may be absent or wrong |
| distinguish offline reading from offline reduction | project | metadata access does not supply geometry or integrals |
| preserve source inputs and append mutation events | project | reproducibility and rollback |
| inspect the rendered figure | project | successful export does not prove correct content |

## Threshold completeness

A reusable threshold contains:

`metric + scope + location/time + operator + value + units + denominator/window + sign convention + source`

Examples of incomplete statements:

- “residual below 1e-3” without equation, scaling and monitor behavior;
- “mass imbalance below 1%” without flux set, signs and denominator;
- “acceptable y+” without turbulence/wall treatment and wall-area coverage;
- “good mesh quality” without metric, element context and solver limit;
- “grid independent” without target metric, mesh family and tolerance.
- “refined to the paper scheme” without the named zones, a predeclared metric, and any named zone recorded absent;

No fixed residual, mesh-quality, y+, balance, time-step or grid-count threshold is universal.

## Official examples versus rules

Tutorial iteration counts, relaxation factors, time scales, discretization schemes and balance tolerances are case-specific examples. Reuse their operation pattern only after confirming matching physics and version. Never present a tutorial value as a universal Fluent requirement.

## Specialized models

UDFs, combustion, radiation, acoustics, multiphase, porous media, overset, rotating/sliding and moving/deforming mesh require matching model documentation before mutation. The common loop and evidence contract still apply; unsupported model-specific thresholds remain `unverified`.

## Conflicts

When sources disagree, write a provenance record:

```text
claim; source A and scope; source B and scope; chosen interpretation;
reason; affected gates; unresolved risk
```

Do not silently select the value that makes a gate pass.

## Audit result

If authoritative support cannot be reached, classify the criterion as `task` or `unverified`. A precise project criterion may still be useful, but it must not be labelled an official Fluent rule.

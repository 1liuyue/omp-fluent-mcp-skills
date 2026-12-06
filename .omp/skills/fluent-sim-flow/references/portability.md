# Portability contract

The skill must work when copied as a directory into another project. Project facts are discovered at runtime or supplied by an optional adapter; they are never embedded in the generic workflow. `references/adapters.md` routes discovered capabilities; this file states what must remain true across projects.

## Required capabilities, not products

| Capability | Examples | Required behavior |
| --- | --- | --- |
| environment inspection | shell, package metadata, solver launcher | report actual versions and compatibility |
| live solver control | MCP, PyFluent, another supported API | status, read, discover, mutate, readback, lifecycle |
| offline case/data reading | client file reader, DPF | declare whether it can read metadata only or also reduce fields |
| file evidence | local or remote filesystem | unique output lineage, metadata, logs |
| numerical extraction | solver reports, DPF, exported data | explicit entity, time, location, weighting, units |
| visual inspection | solver renderer, host-side renderer, image viewer | inspect the actual artifact and record the renderer |
| comparison | isolated two-session compare, study records | include session and license cost |
| compatibility probe | version/profile report plus an exercised route | separate official support from runtime qualification |
| control plane (optional) | Workbench launch/connect/status | connectivity and version only |

Tool names are adapters. If one is absent, select another supported adapter with the same capability; do not weaken the gate. A read-only capability is not a reduction capability: a reader that lists fields and vertices cannot produce an area-weighted average, an integral or a conservation balance without geometry and reduction support.

## Runtime discovery

Before using project conventions, inspect in this order:

1. project instructions, the external adapter document and the existing run layout;
2. solver/product environment variables and the actual executable;
3. project Python environments and installed package versions;
4. live tool schemas and session status, including `using`, `ansys.fluent.core.offline`, `fields.solution_variable_data`, `switch_to_meshing`, `VariableCatalog` and the diagnostics logger;
5. existing scripts and their `--help` or configuration;
6. prior run records compatible with the current schema.

Treat documentation that copies discoverable versions, paths or tool inventories as a cache. Runtime evidence outranks the cache. Dependency resolution, import success and server startup are separate from session, result and physics success.

## Optional project adapter

A project may provide one adapter document outside the shared skill package. It should contain only facts that runtime discovery cannot cheaply infer:

- supported solver/client combinations and why;
- preferred live-control route and prohibited escape hatches;
- local run-directory convention;
- interpreter, environment and profile facts;
- domain-specific reference definitions;
- commands that implement the generic evidence contract;
- ownership and lifecycle constraints for shared infrastructure.

The adapter cannot redefine verdict meanings, suppress core gates, invent official support or authorize side effects. If absent, the common flow still runs using discovered capabilities.

## Degraded capability

| Missing capability | Result |
| --- | --- |
| no live solver | audit saved files or BLOCK live operations |
| offline reader without reduction | keep averages, integrals and conservation `UNKNOWN`; use DPF or a live report |
| no supported field reader | keep the metric `UNKNOWN`; request or export through the solver |
| no DPF route | keep offline result claims `UNKNOWN`; do not substitute a partial reader |
| no renderer | export source data and mark visual inspection BLOCKED |
| host-side renderer only | record the renderer; keep solver-native claims separately |
| no comparison tool | run two sequential owned sessions and include their cost |
| no compatibility report | derive runtime qualification from the exercised route; do not claim official support |
| no control-plane tool | mark the Workbench claim `BLOCKED` |
| no project checker | evaluate gates directly into `gates.json` |
| no batch or parametric API | run isolated child cases serially with a study manifest |

A fallback changes the implementation, not the physical definition or acceptance criterion.

## Share checklist

The copied package passes when:

- no absolute project path, local case name, operating point, installed version, service pack or tool count appears in generic files;
- all references resolve inside the package;
- both checkers use only the standard library and package-relative paths;
- examples use fictional inputs and do not depend on repository scripts;
- project-specific evidence and environment facts remain outside the package.

Run `python scripts/lint.py` from the copied skill directory, or pass its path from anywhere, and use `--report <path>` when a persisted validation artifact is required. Check a run's evidence closure with `python scripts/validate_run.py <run-dir>`; it reads the run directory only and writes nothing unless `--report` names a path outside it. Both checkers refuse to overwrite an existing `--report` target unless `--force-report` is given, and protected directories stay refused either way.

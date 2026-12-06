# Resource pressure and memory recovery

Use when launch, read, indexing or field extraction stalls; the OS reports low memory or commit; a client raises a memory failure; Fluent exits unexpectedly; or several sessions compete for RAM.

## Diagnose the layer

| Layer | Typical evidence | First containment |
| --- | --- | --- |
| host | low available RAM/commit, paging, low disk for pagefile or checkpoints | stop new launches and bulk exports |
| solver process | solver transcript reports allocation failure or exit; process RSS grows with mesh or models | preserve checkpoint if responsive; inspect solver status |
| control/client | client memory failure while indexing, cataloguing or converting arrays; solver remains alive | keep the solver; abandon the client operation; reconnect with a bounded query |
| post-processing | full-mesh arrays, several fields or times retained simultaneously | stream or chunk by field, zone and time; release one batch before the next |
| render/GUI | off-screen renderer or GPU/CPU memory failure | preserve raw data; retry one scene with reduced rendering load |

A client-side failure does not prove the solver failed. A cancelled request does not prove it stopped.

## Closed-loop recovery

1. **Freeze:** launch nothing else; stop repeated indexing, comparison or full-field requests.
2. **Observe:** record timestamp, available/total RAM, commit/pagefile, free disk, relevant process RSS, active sessions, mesh size, precision, processes, active models, operation and the original error or log.
3. **Classify:** host, solver, client, post-processing or render. Check live session and solver status before process action.
4. **Protect:** if the existing solver responds and owns useful state, write a new checkpoint pair inside the run directory. Do not initialize or overwrite the source.
5. **Reduce peak memory:** one session at a time; serialize design points, comparisons and extra-session readers; use bounded metadata/zone/field/time queries; stream results; avoid duplicate case loads; close only owned idle sessions; launch headless when rendering is unnecessary; reduce parallel processes when per-process overhead dominates.
6. **Recover:** solver alive → reconnect or reuse, verify loaded case/data and iteration/time, then continue; solver died → start one compatible session and load the latest verified checkpoint pair; client or index failed → use targeted paths or another adapter, not a rebuilt global index; host commit exhausted → free owned workloads, and with authorization and adequate disk adjust virtual-memory policy, reboot if required, then re-run Preflight.
7. **Probe:** one cheap status or read operation only. Record memory and solver metrics. The probe does not initialize, iterate, advance time, or extract a field.
8. **Continue:** only when the probe passes and headroom is stable. A bounded solve segment is allowed only when the original mode already authorized iteration, and only inside the original stopping criteria and checkpoint cadence. Otherwise continue with one chunked read or extraction. The probe itself authorizes neither.
9. **Verify:** rerun gates invalidated by restart, process-count or numerical changes, or checkpoint rollback. Record lost iterations/time and whether reproducibility changed.

## Changes requiring a new contract

Do not silently reduce precision, change solver/model/mesh, drop equations, coarsen geometry, shorten physical duration, loosen convergence or omit cases to fit memory. These alter the claim; return to Frame for authorization and comparability analysis.

Changing process count normally preserves the physical contract but can change partitioning and the numerical trajectory. Record it and recheck convergence and target metrics.

## Preventive resource gate

Before expensive work, estimate rather than assume:

- measure memory after launch, after case/data load and during a short representative segment;
- project the peak from the operation actually planned (solve, compare, export, offline read or render);
- include every extra session or child process a comparison or offline reader will start;
- reserve checkpoint/pagefile disk and OS/client headroom;
- set a project-specific abort threshold and a checkpoint-before-abort action;
- schedule studies and comparisons serially by default; parallelize only after measured per-run headroom supports it.

There is no universal RAM-per-cell constant: precision, element type, equations, phases/species, coupled algorithms, parallel decomposition, monitors and retained fields all matter.

## Reusable lessons

- Record the native transcript and physical/commit state instead of classifying from a connection reset.
- A reduced rank count or no GUI does not prove that commit exhaustion is resolved.
- Verify the active commit limit after a configuration change, not the configured value alone.
- A failure with memory still available may be an API or topology failure, not an out-of-memory event.
- After recovery, read one real point value before any bulk extraction.
- Preserve project-specific reserve thresholds and process caps as project facts; they are not universal rules.

## Recovery evidence

Write `resource_status.json` with observations, classification, containment, checkpoint, changed resources, probe result and continuation decision. Append each state-changing action to `events.jsonl`; retain the original error unchanged.

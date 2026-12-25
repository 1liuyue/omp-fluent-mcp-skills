---
id: omp-public/pitfalls/PF-SP0-MONITORED-EARLY-STOP
kind: pitfall
title: PF-SP0-MONITORED-EARLY-STOP
stage:
- L3
tags:
- pitfall
- convergence
- sp0
summary: Fluent 24.2 SP0 internal check_convergence=True stops iterate(batch_iterations)
  after 1 iteration once default residual thresholds are met, turning monitored batches
  into slow 1-step polling loops.
applies_to:
- all
severity: major
symptom_patterns:
- completed.*1.*batch
- premature.*convergence.*stop
code_patterns:
- check_convergence
auto_action: suppress_native_early_stop
---

## Symptom

During platform-monitored steady solves (`StabilityWindow` / `RegionalConvergence`), Fluent 24.2 SP0 (build 10192) stops `iterate(iter_count=10)` after a single iteration once its internal default residual criteria (`1e-3`) are satisfied, even though the stability window has not completed `min_span_iterations`. Live SP0 measurement on a 160-cell porous channel showed 22 single-step batches (80.5 s) instead of 6 full 10-step batches (39.1 s).

## Verified Fix

Disable per-equation `sol.monitor.residual.equations[name].check_convergence.set_state(False)` at monitored-stage entry (preserving `monitor=True`, `criterion_type="absolute"`, and `absolute_criteria`), and restore `check_convergence.set_state(True)` before `verify_settings`, recovery, and in `finally`.

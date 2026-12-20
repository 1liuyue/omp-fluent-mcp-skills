---
id: omp-public/pitfalls/PF-FSI-POP-GAUGE
kind: pitfall
title: PF-FSI-POP-GAUGE
stage:
- L3
tags:
- pitfall
- physics
summary: Fluent Intrinsic One-Way FSI requires checking expert.include_pop_in_fsi_force
  (absolute vs gauge pressure load) and freezing flow equations before solving structural
  displacement.
applies_to:
- all
severity: major
symptom_patterns:
- intrinsic fsi
- include_pop_in_fsi_force
code_patterns:
- linear-elasticity
auto_action: verify_intrinsic_fsi_controls
---

## Symptom

Fluent Intrinsic One-Way FSI requires checking expert.include_pop_in_fsi_force (absolute vs gauge pressure load) and freezing flow equations before solving structural displacement.

## Verified Fix

Set structure.expert.include_pop_in_fsi_force explicitly, freeze flow/turbulence equations, then iterate structural steps.

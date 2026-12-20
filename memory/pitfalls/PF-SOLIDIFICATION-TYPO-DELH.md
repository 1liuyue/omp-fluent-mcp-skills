---
id: omp-public/pitfalls/PF-SOLIDIFICATION-TYPO-DELH
kind: pitfall
title: PF-SOLIDIFICATION-TYPO-DELH
stage:
- L3
tags:
- pitfall
- physics
summary: Fluent's solidification liquidus temperature key is spelled 'tliqidus' (missing
  second 'u') and latent heat requires low under_relaxation['delh'] (e.g. 0.1).
applies_to:
- all
severity: major
symptom_patterns:
- tliquidus
- solidification.*diverge
code_patterns:
- tliquidus
auto_action: fix_tliqidus_and_delh
---

## Symptom

Fluent's solidification liquidus temperature key is spelled 'tliqidus' (missing second 'u') and latent heat requires low under_relaxation['delh'] (e.g. 0.1).

## Verified Fix

Probe material keys before writing (use 'tliqidus') and reduce under_relaxation['delh'] during transient melt-front advance.

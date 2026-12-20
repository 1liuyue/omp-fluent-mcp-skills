---
id: omp-public/pitfalls/PF-MP-PHASE-PATH
kind: pitfall
title: PF-MP-PHASE-PATH
stage:
- L3
tags:
- pitfall
- physics
summary: Multiphase BCs nest under .phase['mixture'|'<phase>'] and VOF region patching
  must run after initialize().
applies_to:
- all
severity: major
symptom_patterns:
- phase_selection_required
- vof.*patch
code_patterns:
- multiphase.*(vof|mixture)
auto_action: verify_multiphase_patch_order
---

## Symptom

Multiphase BCs nest under .phase['mixture'|'<phase>'] and VOF region patching must run after initialize().

## Verified Fix

Run initialization.initialize() first, then initialization.patch.calculate_patch(domain=..., registers=..., variable='mp', value=...).

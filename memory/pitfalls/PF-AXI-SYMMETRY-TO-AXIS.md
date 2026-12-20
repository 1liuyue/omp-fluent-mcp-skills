---
id: omp-public/pitfalls/PF-AXI-SYMMETRY-TO-AXIS
kind: pitfall
title: PF-AXI-SYMMETRY-TO-AXIS
stage:
- L3
tags:
- pitfall
- physics
summary: 2D axisymmetric or swirl simulations fail or diverge if the r=0 centerline
  remains type 'symmetry' instead of 'axis'.
applies_to:
- all
severity: blocker
symptom_patterns:
- axisymmetric.*symmetry
- floating point exception.*axis
code_patterns:
- two_dim_space\s*=\s*["'](axisymmetric|swirl)["']
auto_action: convert_symmetry_to_axis
---

## Symptom

2D axisymmetric or swirl simulations fail or diverge if the r=0 centerline remains type 'symmetry' instead of 'axis'.

## Verified Fix

Convert the centerline zone to 'axis' via boundary_conditions.set_zone_type before solving.

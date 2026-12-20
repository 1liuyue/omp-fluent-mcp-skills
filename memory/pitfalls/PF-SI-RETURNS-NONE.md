---
id: omp-public/pitfalls/PF-SI-RETURNS-NONE
kind: pitfall
title: PF-SI-RETURNS-NONE
stage:
- L3
- L4
tags:
- pitfall
- solver-report
summary: results.report.surface_integrals.* prints to console and returns None in
  Fluent 24.2, silently breaking subscripted flux/y+ diagnostics and conservation
  loops.
applies_to:
- v242-sp0
severity: major
symptom_patterns:
- '''NoneType'' object is not subscriptable'
code_patterns:
- surface_integrals\.[a-z_]+\([^)]*\)\[0\]
auto_action: use_report_definitions_for_flux
---

## Symptom

results.report.surface_integrals.* prints to console and returns None in Fluent 24.2, silently breaking subscripted flux/y+ diagnostics and conservation loops.

## Verified Fix

Use compute_boundary_flux, report_definitions, or scheme.eval instead of subscripting surface_integrals.* return values.

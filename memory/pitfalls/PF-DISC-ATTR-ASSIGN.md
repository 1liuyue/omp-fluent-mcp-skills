---
id: omp-public/pitfalls/PF-DISC-ATTR-ASSIGN
kind: pitfall
title: PF-DISC-ATTR-ASSIGN
stage:
- L3
tags:
- pitfall
- solver-numerics
summary: solution.methods.discretization_scheme is a dict-like flobject in Fluent
  24.2; direct attribute assignment to .pressure raises AttributeError.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- AttributeError:\s*pressure
code_patterns:
- discretization_scheme\.pressure\s*=
auto_action: rewrite_discretization_set_state
---

## Symptom

solution.methods.discretization_scheme is a dict-like flobject in Fluent 24.2; direct attribute assignment to .pressure raises AttributeError.

## Verified Fix

Pass a mapping to `solution.methods.discretization_scheme.set_state({...})` instead of direct attribute assignment.

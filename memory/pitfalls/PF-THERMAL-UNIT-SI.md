---
id: omp-public/pitfalls/PF-THERMAL-UNIT-SI
kind: pitfall
title: PF-THERMAL-UNIT-SI
stage:
- L3
tags:
- pitfall
- physics
summary: Calling units.set_units() changes GUI/TUI display units only; Settings API
  still expects SI (K, rad/s, Pa).
applies_to:
- all
severity: major
symptom_patterns:
- temperature.*kelvin
- angular-velocity.*rev/min
code_patterns:
- set_units\(.*(temperature|angular-velocity)
auto_action: verify_si_units
---

## Symptom

Calling units.set_units() changes GUI/TUI display units only; Settings API still expects SI (K, rad/s, Pa).

## Verified Fix

Always write Kelvin / rad/s / Pa through session.settings, or pass explicit unit strings in named_expressions.

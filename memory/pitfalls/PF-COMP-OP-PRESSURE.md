---
id: omp-public/pitfalls/PF-COMP-OP-PRESSURE
kind: pitfall
title: PF-COMP-OP-PRESSURE
stage:
- L3
tags:
- pitfall
- physics
summary: Compressible ideal-gas / density-based setups require explicit operating_pressure
  accounting (often 0 Pa for absolute-pressure BCs).
applies_to:
- all
severity: major
symptom_patterns:
- density-based.*operating_pressure
- ideal-gas.*negative.*pressure
code_patterns:
- density-based
auto_action: verify_operating_pressure
---

## Symptom

Compressible ideal-gas / density-based setups require explicit operating_pressure accounting (often 0 Pa for absolute-pressure BCs).

## Verified Fix

Verify operating_pressure and ensure boundary pressures match gauge vs absolute semantics.

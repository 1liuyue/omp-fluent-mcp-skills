---
id: omp-public/pitfalls/PF-FLUX-PM-BOUNDARIES
kind: pitfall
title: PF-FLUX-PM-BOUNDARIES
stage:
- L3
- L4
tags:
- pitfall
- solver-flux
summary: Passing inactive physics= or boundaries= to results.report.fluxes.* triggers
  Scheme 'unbound variable pm/boundaries'.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- unbound variable\s+pm/boundaries
- pm/boundaries
code_patterns:
- fluxes\.[a-z_]+\([^)]*\b(physics|boundaries)\s*=
auto_action: rewrite_flux_call_omit_physics
---

## Symptom

Passing inactive physics= or boundaries= to results.report.fluxes.* triggers Scheme 'unbound variable pm/boundaries'.

## Verified Fix

Use compute_boundary_flux with zones= and omit physics=, boundaries=, and inactive domain=.

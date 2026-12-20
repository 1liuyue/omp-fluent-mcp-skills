---
id: omp-public/pitfalls/PF-CHT-SLIT-SOLID
kind: pitfall
title: PF-CHT-SLIT-SOLID
stage:
- L3
tags:
- pitfall
- physics
summary: Multi-solid CHT meshes sharing an interior face between dissimilar solids
  require slitting into coupled wall/shadow pairs.
applies_to:
- all
severity: major
symptom_patterns:
- different solid.*interior
- slit_interior_between_diff_solids
code_patterns: []
auto_action: slit_diff_solids
---

## Symptom

Multi-solid CHT meshes sharing an interior face between dissimilar solids require slitting into coupled wall/shadow pairs.

## Verified Fix

Call session.settings.mesh.modify_zones.slit_interior_between_diff_solids() after reading/switching to solver.

---
id: omp-public/pitfalls/PF-VIZ-INVERTED-QUIVER
kind: pitfall
title: PF-VIZ-INVERTED-QUIVER
stage:
- L4
- L5
tags:
- pitfall
- visualization
summary: Using Matplotlib quiver angles='uv' with invert_x/invert_y silently flips
  vector direction.
applies_to:
- all
severity: blocker
symptom_patterns:
- angles.*uv.*invert
code_patterns:
- angles\s*=\s*["']uv["']
auto_action: enforce_quiver_angles_xy
---

## Symptom

Using Matplotlib quiver angles='uv' with invert_x/invert_y silently flips vector direction.

## Verified Fix

Always use angles='xy', scale_units='xy', pivot='mid' and verify against quadrant_mean_vectors.

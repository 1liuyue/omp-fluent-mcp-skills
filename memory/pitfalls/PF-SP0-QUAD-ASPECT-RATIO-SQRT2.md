---
id: omp-public/pitfalls/PF-SP0-QUAD-ASPECT-RATIO-SQRT2
kind: pitfall
title: PF-SP0-QUAD-ASPECT-RATIO-SQRT2
stage:
- L2
tags:
- pitfall
- mesh
- sp0
summary: Fluent 24.2 SP0 reports Maximum Aspect Ratio = 1.41421 (sqrt(2)) on a perfectly
  orthogonal 2D square quadrilateral mesh; do not misclassify it as cell distortion.
applies_to:
- all
severity: minor
symptom_patterns:
- Maximum Aspect Ratio.*1\.41421
- aspect ratio.*1\.414
code_patterns: []
auto_action: none
---

## Symptom

On a uniform 2D Cartesian square quadrilateral mesh, Fluent 24.2 SP0 (build 10192) `mesh.quality()` reports `Minimum Orthogonal Quality = 1.0`, `Maximum Cell Squish Index = 0.0`, `max_skewness ~ 1e-10`, yet `Maximum Aspect Ratio = 1.41421356...` (`sqrt(2)`).

## Verified Fix

Recognize that Fluent's 2D quadrilateral aspect-ratio definition evaluates to `sqrt(2)` (~1.41421) for an ideal square cell. Judge 2D quad quality jointly with `min_orthogonal_quality`, `max_skewness`, and `min_expansion_ratio`, not by expecting `aspect_ratio == 1.0`.

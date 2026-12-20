---
id: omp-public/pitfalls/PF-PARAM-CWD-DRIFT
kind: pitfall
title: PF-PARAM-CWD-DRIFT
stage:
- L3
- L4
tags:
- pitfall
- parametric
summary: Parametric study updates switch Fluent's working directory to design-point
  subfolders, causing relative export_design_table paths to land unexpectedly.
applies_to:
- all
severity: major
symptom_patterns:
- export_design_table.*not found
code_patterns:
- export_design_table
auto_action: enforce_absolute_parametric_paths
---

## Symptom

Parametric study updates switch Fluent's working directory to design-point subfolders, causing relative export_design_table paths to land unexpectedly.

## Verified Fix

Always pass an absolute filepath under <run_dir> to export_design_table() and parametric_project.save_as/archive().

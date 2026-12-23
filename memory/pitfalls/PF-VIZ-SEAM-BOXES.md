---
id: omp-public/pitfalls/PF-VIZ-SEAM-BOXES
aliases: [分区接缝, 切面黑框, 黑色方框, 分片黑缝]
kind: pitfall
title: PF-VIZ-SEAM-BOXES
stage:
- L4
- L5
tags:
- pitfall
- visualization
summary: Unwelded duplicate vertices on cut-plane partition seams render as spurious
  interior black boxes.
applies_to:
- all
severity: major
symptom_patterns:
- multiple_outline_loops_verify_topology
- welded_seam_vertices_inspect_visually
code_patterns: []
auto_action: enable_seam_welding
---

## Symptom

Unwelded duplicate vertices on cut-plane partition seams render as spurious interior black boxes.

## Verified Fix

Enable seam vertex welding (tolerance=1e-6) before nodal averaging and boundary edge extraction.

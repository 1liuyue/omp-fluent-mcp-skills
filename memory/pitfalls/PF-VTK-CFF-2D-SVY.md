---
id: omp-public/pitfalls/PF-VTK-CFF-2D-SVY
aliases: [二维组分读取错位, 组分场错位, 二维场错位]
kind: pitfall
title: PF-VTK-CFF-2D-SVY
stage:
- L4
tags:
- pitfall
- post-offline
summary: vtkFLUENTCFFReader scrambles 2D (N, n_species) SV_Y arrays in Fluent .dat.h5
  files, producing corrupted ~0.5 means across columns.
applies_to:
- all
severity: blocker
symptom_patterns:
- SV_Y.*0\.5
- operands could not be broadcast.*\(\d+,2\)
code_patterns:
- cell_data\[['"]SV_Y['"]\]
auto_action: read_sv_y_via_h5py
---

## Symptom

vtkFLUENTCFFReader scrambles 2D (N, n_species) SV_Y arrays in Fluent .dat.h5 files, producing corrupted ~0.5 means across columns.

## Verified Fix

Read `results/1/phase-1/cells/SV_Y/1[:, species_index]` directly from `.dat.h5` via `h5py` instead of `vtkFLUENTCFFReader`.

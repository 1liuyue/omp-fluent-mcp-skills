---
id: omp-public/pitfalls/PF-INTERP-READ-OK
kind: pitfall
title: PF-INTERP-READ-OK
stage:
- L3
tags:
- pitfall
- solver-init
summary: Calling tui.file.interpolate.read_data(path) after initialization fails on
  the overwrite confirmation prompt; catching the error silently falls back to a full
  cold solve.
applies_to:
- v242-sp0
severity: major
symptom_patterns:
- Please answer o\[k\] or c\[ancel\]
code_patterns:
- file\.interpolate\.read_data\(\s*[^"'o]
auto_action: pass_ok_to_interpolate_read
---

## Symptom

Calling tui.file.interpolate.read_data(path) after initialization fails on the overwrite confirmation prompt; catching the error silently falls back to a full cold solve.

## Verified Fix

Use omp_platform.species_and_offline.read_interpolation_strict(session, ip_path) which passes ('ok', str(path)) and fails loudly on error.

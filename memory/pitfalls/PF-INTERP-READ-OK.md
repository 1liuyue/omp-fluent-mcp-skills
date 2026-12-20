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

Pass explicit overwrite confirmation `tui.file.interpolate.read_data('ok', str(ip_path))` and fail loudly on any TUI error instead of silently falling back to a cold solve.

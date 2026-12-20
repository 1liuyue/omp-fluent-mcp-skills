---
id: omp-public/pitfalls/PF-MESH-NONASCII-STEP
kind: pitfall
title: PF-MESH-NONASCII-STEP
stage:
- L2
tags:
- pitfall
- geometry
summary: Non-ASCII CAD/STEP solid or face labels import as garbled '____' zone names.
applies_to:
- all
severity: major
symptom_patterns:
- freeparts-____
- ____
code_patterns: []
auto_action: generate_ascii_step_copy
---

## Symptom

Non-ASCII CAD/STEP solid or face labels import as garbled '____' zone names.

## Verified Fix

Keep source CAD read-only and generate a traceable ASCII-only STEP copy under <run_dir>/geometry/ with B-Rep parity manifest.

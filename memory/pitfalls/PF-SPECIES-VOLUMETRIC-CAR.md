---
id: omp-public/pitfalls/PF-SPECIES-VOLUMETRIC-CAR
kind: pitfall
title: PF-SPECIES-VOLUMETRIC-CAR
stage:
- L3
tags:
- pitfall
- solver-species
summary: 'Assigning a Python list directly to mixture.species.volumetric_species triggers
  Scheme ''CAR: invalid argument [1]: wrong type [not a pair]'' in Fluent 24.2.'
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- 'CAR: invalid argument \[1\]: wrong type \[not a pair\]'
code_patterns:
- \.species\.volumetric_species\s*=
auto_action: use_tui_mixture_change_create
---

## Symptom

Assigning a Python list directly to mixture.species.volumetric_species triggers Scheme 'CAR: invalid argument [1]: wrong type [not a pair]' in Fluent 24.2.

## Verified Fix

Use omp_platform.species_and_offline.configure_two_species_mixture() or TUI define.materials.change_create(..., 'yes', '2', sp0, bulk, '0', '0', 'no', 'no', 'no', 'no', 'no', 'no'), then switch density to volume-weighted-mixing-law and disable auto-enabled energy.

---
id: omp-public/pitfalls/PF-RAD-MC-BANDS
kind: pitfall
title: PF-RAD-MC-BANDS
stage:
- L3
tags:
- pitfall
- physics
summary: Monte Carlo radiation multibands must be created in ascending wavelength
  order, vacuum spaces need solid vacuum zones, and transparent lenses require participates_in_radiation=True.
applies_to:
- all
severity: major
symptom_patterns:
- monte-carlo.*band
- participates_in_radiation
code_patterns:
- radiation.*monte-carlo
auto_action: audit_mc_radiation_setup
---

## Symptom

Monte Carlo radiation multibands must be created in ascending wavelength order, vacuum spaces need solid vacuum zones, and transparent lenses require participates_in_radiation=True.

## Verified Fix

Create bands from shortest to longest wavelength and enable participates_in_radiation on optical solid zones.

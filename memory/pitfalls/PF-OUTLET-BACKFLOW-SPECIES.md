---
id: omp-public/pitfalls/PF-OUTLET-BACKFLOW-SPECIES
aliases: [回流组分, 回流组份, 倒流组分, 回流质量分数, 回流物种, backflow species]
kind: pitfall
title: PF-OUTLET-BACKFLOW-SPECIES
stage:
- L3
tags:
- pitfall
- solver-species
- outlet-backflow
summary: Pressure-outlet species settings use backflow_species_mass_fraction rather
  than species_mass_fraction.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- no attribute 'species_mass_fraction'.*backflow_species_mass_fraction
code_patterns:
- pressure_outlet\[[^\]]+\]\.species\.species_mass_fraction
auto_action: rewrite_outlet_backflow_species
---

## Symptom

Pressure-outlet species settings use backflow_species_mass_fraction rather than species_mass_fraction.

## Verified Fix

Set outlet.species.backflow_species_mass_fraction[species_name].value.set_state(0.0).

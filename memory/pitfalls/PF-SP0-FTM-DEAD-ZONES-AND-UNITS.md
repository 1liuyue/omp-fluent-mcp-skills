---
id: omp-public/pitfalls/PF-SP0-FTM-DEAD-ZONES-AND-UNITS
kind: pitfall
title: PF-SP0-FTM-DEAD-ZONES-AND-UNITS
stage:
- L2
- L3
tags:
- pitfall
- meshing
- ftm
- units
- sp0
summary: Fluent 24.2 SP0 Fault-Tolerant Meshing switch_to_solver retains dead CAD origin-* face zones (zoneType=40, c0=0, c1=0) in CFF HDF5 and already outputs .fmd geometry in SI meters without extra 0.001 scaling.
applies_to:
- all
severity: major
symptom_patterns:
- Missing or extraneous adjacency.*origin-
- zoneType.*40
- Domain Extents.*e-04.*fmd
code_patterns:
- Fault-tolerant Meshing.*scale_to_m
auto_action: ignore_dead_zonetype_40_and_verify_si_extents
---

## Symptom

After running `Fault-tolerant Meshing` and calling `switch_to_solver()` on `.fmd` geometry in Fluent 24.2 SP0:
1. Original CAD surface zones (`origin-*`) remain inside `volume.cas.h5` as `zoneType = 40` dead face zones with `c0 = 0, c1 = 0`, which do not appear in active solver `boundary_zones` and break naive CFF adjacency parsers that expect every face to have `c0 >= 1`.
2. `.fmd` geometry switched to solver is already scaled to SI meters (`x in [0.215, 0.539] m`); applying `scale_to_m = 0.001` silently shrinks the domain by 1000x to sub-millimeter extents.

## Verified Fix

1. In offline CFF topology/quality checks, allow `c0 == 0` strictly when `c1 == 0` AND `zoneType == 40`, excluding those dead zones from cell-shell closure and bounding boxes while failing closed on active zones missing `c0`.
2. Verify `Domain Extents` in `native-check.trn` before setting `scale_to_m` on FTM workflows; omit `scale_to_m` when Fluent Meshing already emits SI meters.

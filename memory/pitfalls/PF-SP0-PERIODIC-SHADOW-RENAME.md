---
id: omp-public/pitfalls/PF-SP0-PERIODIC-SHADOW-RENAME
kind: pitfall
title: PF-SP0-PERIODIC-SHADOW-RENAME
stage:
- L2
- L3
tags:
- pitfall
- meshing
- periodic
- cff
- sp0
- multi-region
summary: In Fluent 24.2 SP0, Solver read_case() canonicalizes periodic shadow zone names (zoneType=8) to '<primary>-shadow' while preserving face zone ID and bidirectional shadowZoneId; additionally, CFF faces/c1 omits all zones with shadowZoneId != 0 (periodic/shadow and coupled walls).
applies_to:
- all
severity: major
symptom_patterns:
- regional_periodic_missing
- Missing or extraneous adjacency
- incomplete_native_mesh_check.*Periodic zone
code_patterns:
- shadowZoneId
- periodic_pairs
- native_mesh_check
auto_action: canonicalize_periodic_shadow_name_and_skip_shadowed_c1
---

## Symptom

1. Meshing writes a translational periodic pair with custom shadow names (e.g. `periodic-6-high` / `shaddow-6-low`), but when Solver loads that `.cas.h5` via `read_case()`, Fluent 24.2 SP0 renames the `zoneType=8` shadow zone to `<primary>-shadow` (`periodic-6-high-shadow`) while keeping identical `id` and `shadowZoneId`.
2. In CFF HDF5 `.cas.h5`, `faces/c1` is populated **iff** `c1 != 0 and shadowZoneId == 0`; periodic/shadow zones (`zoneType` 12/8) and coupled walls (`zoneType=3, shadowZoneId != 0`) report nonzero `zoneTopology.c1` yet omit `faces/c1`, and NCI overlay zones store `nnodes=0` in `faces/nodes`.
3. `mesh check` emits `Periodic zone <id>: x/y/z-translation: ...` lines between `Checking mesh...` and `Done.`.

## Verified Fix

1. Match periodic shadows by exact name or `<primary>-shadow` verified via `faces[shadow]['id'] == faces[primary]['shadowZoneId']`.
2. In CFF `face_topology`, expect `faces/c1` only where `c1 != 0 and shadowZoneId == 0`, and mask NCI overlay zones (`nciTopology`) out of active base cell-shell closure/volume calculations.
3. Parse strictly bounded `Periodic zone <id>: ...` lines inside `native_mesh_check`.

---
id: omp-public/pitfalls/PF-SP0-WTG-MULTI-VOLUME-NAMES
kind: pitfall
title: PF-SP0-WTG-MULTI-VOLUME-NAMES
stage:
- L2
tags:
- pitfall
- meshing
- watertight-geometry
- sp0
- multi-region
summary: In Fluent 24.2 SP0 Watertight Geometry with SetupType 'both fluid and solid regions and/or voids', Create Regions with NumberOfFlowVolumes > 1 may start numbering fluid volumes at fluid:0 with non-contiguous indices, and unexcluded solid bodies remain volume-meshed unless marked dead in Update Regions.
applies_to:
- all
severity: major
symptom_patterns:
- mesh_region_mismatch.*fluid:0
- NumberOfFlowVolumes
- ShowSolidFluidMeshed
code_patterns:
- NumberOfFlowVolumes
- Update Regions.*RegionTypeList
auto_action: verify_wtg_region_names_and_mark_unused_solids_dead
---

## Symptom

When running a Watertight Geometry workflow on a multi-body CAD assembly with `SetupType = "The geometry consists of both fluid and solid regions and/or voids"` and `Create Regions (NumberOfFlowVolumes > 1)` in Fluent 24.2 SP0:

1. Auto-created fluid cavity names can start at `fluid:0` and skip indices (for example `fluid:0`, `fluid:1`, `fluid:3`) rather than consecutive `1..N`, causing `mesh_region_mismatch` if specs assume `1..N` naming from newer Fluent versions.
2. Any solid bodies not explicitly switched to `dead` in `Update Regions` are volume-meshed as solid cell zones, dramatically inflating cell count, runtime, and unexpected cell-zone lists.

## Verified Fix

Inspect the actual `BLRegionList` / `topology.cell_zones` emitted by Fluent 24.2 SP0 `Create Regions`, bind exact region names (or rename deterministically in `Update Regions`), and set non-simulated casing/structural solid bodies to `RegionTypeList: "dead"` in `Update Regions` before `Generate the Volume Mesh`.

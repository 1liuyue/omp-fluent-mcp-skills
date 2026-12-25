---
id: omp-public/pitfalls/PF-SP0-AXIS-AUTO-RENAME
kind: pitfall
title: PF-SP0-AXIS-AUTO-RENAME
stage:
- L3
tags:
- pitfall
- physics
- axisymmetric
- sp0
summary: Converting a symmetry boundary to type axis via set_zone_type in Fluent 24.2 SP0 automatically renames symmetry-N to axis-N, breaking frozen zone bindings and final reload readback unless renamed back.
applies_to:
- all
severity: blocker
symptom_patterns:
- missing axis boundary
- final_readback_mismatch.*symmetry
- set_zone_type.*axis
code_patterns:
- set_zone_type\(.*new_type=['"]axis['"]
auto_action: restore_zone_name_after_axis_conversion
---

## Symptom

When converting a 2D axisymmetric centerline boundary from `symmetry` to `axis` using `setup.boundary_conditions.set_zone_type(zone_list=[zone], new_type='axis')`, Fluent 24.2 SP0 silently renames `symmetry-5` to `axis-5`. Subsequent boundary configuration and final cold-reload readback that check the frozen zone name `symmetry-5` then fail with missing axis boundary or `final_readback_mismatch`.

## Verified Fix

Record `before_axis = set(setup.boundary_conditions.axis.get_object_names())` before calling `set_zone_type`, then rename the newly added axis zone back to the original frozen zone name. Keep `pre_convert_zones` separate for initial `load_mesh` checks while expecting post-conversion `'axis'` on `final_reload`.

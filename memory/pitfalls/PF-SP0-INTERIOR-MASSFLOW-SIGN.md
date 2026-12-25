---
id: omp-public/pitfalls/PF-SP0-INTERIOR-MASSFLOW-SIGN
kind: pitfall
title: PF-SP0-INTERIOR-MASSFLOW-SIGN
stage:
- L3
- L4
tags:
- pitfall
- regional
- mass-balance
- fluid-continuity
- sp0
summary: In Fluent 24.2 SP0, surface-massflowrate on an interior face zone (zoneType=2) is positive INTO cell zone c0 (c1 -> c0), matching inward-positive boundary flux convention rather than outward c0 -> c1.
applies_to:
- all
severity: blocker
symptom_patterns:
- mass:.*1\.0
- region:.*relative.*1\.99
- continuity_signs
code_patterns:
- surface-massflowrate.*fluid-continuity
- continuity_signs
auto_action: orient_interior_massflow_positive_into_c0
---

## Symptom

When computing regional mass and advective enthalpy balances across conformal `fluid-continuity` interior faces (`zoneType = 2`) in Fluent 24.2 SP0, assuming `surface-massflowrate > 0` means flow leaving `c0` into `c1` flips the sign of every interior flux. Middle regions cancel the double flip and look balanced, while outer inlet/outlet regions report ~100% mass error (`1.0`) and ~200% energy error (`1.99`).

## Verified Fix

Verify face `c0` against `region_a` cell-zone ID from the CFF `faces/zoneTopology` table and set `into_a_sign = +1` when `c0 == region_a` (`-1` when `c0 == region_b`), because Fluent 24.2 SP0 `surface-massflowrate` on interior zones is inward-positive into `c0` (`c1 -> c0`).

---
id: omp-public/pitfalls/PF-RAKE-POINTS-LIMIT-1000
kind: pitfall
title: PF-RAKE-POINTS-LIMIT-1000
stage:
- L3
- L4
tags:
- pitfall
- surface
- rake
- sampling
- range-limit
summary: Fluent rake surface number_of_points is hard-capped at 1000 (allowed range
  2..1000); requesting >1000 points fails with 'Value is not in range'.
applies_to:
- v242-sp0
severity: major
symptom_patterns:
- Value is not in range.*Error Object:\s*\(2\s+1000\)
- Error Object:\s*\(2\s+1000\)
code_patterns:
- number_of_points\s*=\s*(100[1-9]|10[1-9]\d|1[1-9]\d{2}|[2-9]\d{3,})
auto_action: split_rake_into_subsegments_le_1000
---

## Symptom

Setting `rake_surface.number_of_points` above `1000` (e.g., `1200` for high-resolution acoustic chord or profile sampling) is rejected by Fluent with:

```
Value is not in range / Error Object: (2 1000)
```

Live probes confirm `999` and `1000` are accepted, whereas `1001` and above fail closed.

## Verified Fix

Split any sampling line requiring `> 1000` points into two or more contiguous sub-rakes (each with `number_of_points <= 1000`), deduplicate the shared midpoint when concatenating, and keep all coordinate/field arrays finite.

---
id: omp-public/pitfalls/PF-MSH-SECTION45-DEC-HEX
kind: pitfall
title: PF-MSH-SECTION45-DEC-HEX
stage:
- L2
- L3
tags:
- pitfall
- meshing
- fluent-msh
- zone-id
summary: Fluent ASCII .msh uses hexadecimal zone IDs in sections (12)/(13) but decimal
  zone IDs in section (45); mixing bases causes Fluent to skip zone names.
applies_to:
- all
severity: warning
symptom_patterns:
- Skipping zone .+ \(not referenced by grid\)
code_patterns:
- \(45\s+\([0-9a-f]+\s+(fluid|wall|velocity-inlet|pressure-outlet|interior)
auto_action: convert_section45_zone_ids_to_decimal
---

## Symptom

When generating a Fluent ASCII `.msh` file programmatically, writing the same hexadecimal zone ID used in section `(12 ...)` / `(13 ...)` (e.g., `10`..`15` for `0x10`..`0x15`) into section `(45 ...)` causes Fluent to log:

```
Skipping zone inlet (not referenced by grid).
```

and silently fall back to auto-generated names such as `velocity-inlet-18` and `pressure-outlet-19`.

## Verified Fix

Always write **decimal** zone IDs in section `(45 (id type name)())` matching the numeric value of the **hexadecimal** zone IDs in sections `(12)` / `(13)`.

Example: `(13 (12 ...))` (hex `0x12` = decimal `18`) pairs with `(45 (18 velocity-inlet inlet)())`.

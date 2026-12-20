---
id: omp-public/pitfalls/PF-MESH-BOI-RELATIVE-LENGTH
kind: pitfall
title: PF-MESH-BOI-RELATIVE-LENGTH
stage:
- L2
tags:
- pitfall
- meshing-workflow
summary: Setting BOI SizeRelativeLength='no' triggers missing-Labels failure in Watertight.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- missing.*Labels
- SizeRelativeLength
code_patterns:
- SizeRelativeLength["']?\s*[:=]\s*["']?(no|false|False)
auto_action: set_boi_directly_specify_coordinates
---

## Symptom

Setting BOI SizeRelativeLength='no' triggers missing-Labels failure in Watertight.

## Verified Fix

Use create_local_refinement_regions with CreationMethod='Box' and SizeRelativeLength='Directly specify coordinates'.

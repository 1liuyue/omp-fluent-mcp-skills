---
id: omp-public/pitfalls/PF-MSH-3D-FACE-ORIENTATION
kind: pitfall
title: PF-MSH-3D-FACE-ORIENTATION
stage:
- L2
tags:
- pitfall
- meshing
- fluent-msh
- 3d
- right-hand-rule
summary: Programmatically written 3D Fluent ASCII .msh faces oriented with outward c0->c1
  normals produce left-handed faces and negative cell volumes; reverse node order to
  c1->c0 so Fluent passes mesh check.
applies_to:
- v242-sp0
severity: blocker
symptom_patterns:
- left-handed faces detected on zone
- minimum volume \(m3\):\s*-
code_patterns:
- \(13\s+\([0-9a-f]+\s+[0-9a-f]+\s+[0-9a-f]+\s+[0-9a-f]+\s+4\)
auto_action: reverse_3d_face_node_winding
---

## Symptom

When writing a 3D structured hexahedral Fluent ASCII `.msh` file with face node winding pointing from `c0` toward `c1` (outward from `c0`), Fluent 24.2 SP0 reports:

```
WARNING: left-handed faces detected on zone 17: 0 right-handed, N left-handed.
minimum volume (m3): -...
WARNING: Mesh check failed.
```

## Verified Fix

Reverse the 4-node winding order `(n0, n1, n2, n3)` to `(n3, n2, n1, n0)` so the right-hand rule normal points from `c1` toward `c0` (inward into `c0`), then re-run `solver.settings.mesh.check()` and verify strictly positive `minimum volume` and zero left-handed face warnings.

*(Verified directly against Ansys Fluent 24.2 SP0 on a 2,176-cell conformal 3D hexahedral mixing junction mesh.)*

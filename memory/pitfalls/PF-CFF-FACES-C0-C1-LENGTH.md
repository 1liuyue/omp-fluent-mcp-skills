---
id: omp-public/pitfalls/PF-CFF-FACES-C0-C1-LENGTH
kind: pitfall
title: PF-CFF-FACES-C0-C1-LENGTH
stage:
- L4
tags:
- pitfall
- post-offline
- cff
- h5py
summary: In Fluent CFF .cas.h5 files, meshes/1/faces/c0/1 stores all faces (interior
  + boundary) while c1/1 only stores interior faces; indexing c1 with a c0-length array
  raises IndexError.
applies_to:
- all
severity: warning
symptom_patterns:
- boolean index did not match indexed array along axis 0
- faces/c1/1
code_patterns:
- chf\[['"]meshes/1/faces/c1/1['"]\]
auto_action: slice_face_midpoints_to_c1_length
---

## Symptom

When reconstructing cell centroids offline from a Fluent Common Fluids Format (`.cas.h5`) file via `h5py`, assuming `meshes/1/faces/c0/1` and `meshes/1/faces/c1/1` have identical lengths fails with:

```
IndexError: boolean index did not match indexed array along axis 0
```

because boundary faces have no second adjacent cell (`c1`) entry in the HDF5 dataset.

## Verified Fix

Read `c0` across all faces, and slice the face-midpoint/node array to `len(c1)` when accumulating `c1` contributions:

```python
m0 = c0 > 0
np.add.at(c_sum, c0[m0] - 1, f_mid[m0])
np.add.at(c_cnt, c0[m0] - 1, 1.0)

m1 = c1 > 0
f_mid_c1 = f_mid[: c1.shape[0]]
np.add.at(c_sum, c1[m1] - 1, f_mid_c1[m1])
np.add.at(c_cnt, c1[m1] - 1, 1.0)
```
